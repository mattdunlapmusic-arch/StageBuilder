// StageBuilder front end — Studio Look & Studio Preview Bus. Plain JS, no build step.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const main = $("#main");
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const KEYS = ["C","Db","D","Eb","E","F","Gb","G","Ab","A","Bb","B","Cm","C#m","Dm","Ebm","Em","Fm","F#m","Gm","G#m","Am","Bbm","Bm"];
const RELATIVE = {C:"Am",Db:"Bbm",D:"Bm",Eb:"Cm",E:"C#m",F:"Dm",Gb:"Ebm",G:"Em",Ab:"Fm",A:"F#m",Bb:"Gm",B:"G#m"};
Object.entries({...RELATIVE}).forEach(([a,b]) => RELATIVE[b] = a);
const LOOKS = ["obsidian", "sanctuary", "midnight", "warm", "mono", "graphite"];

// ---------- Studio Look & Unified Accent ----------
function getLook() {
  try { const v = localStorage.getItem("sb_look"); if (LOOKS.includes(v)) return v; } catch {}
  return "obsidian";
}
function getUnified() {
  try { return localStorage.getItem("sb_unified") === "1"; } catch { return false; }
}
function applyLook(look, persist = true) {
  const lk = LOOKS.includes(look) ? look : "obsidian";
  document.documentElement.dataset.look = lk;
  if ($("#lookPick")) $("#lookPick").value = lk;
  if ($("#ui_look")) $("#ui_look").value = lk;
  if (persist) { try { localStorage.setItem("sb_look", lk); } catch {} }
  if ($("#timeline") && state.song) draw();
}
function applyUnified(on, persist = true) {
  document.documentElement.dataset.unified = on ? "1" : "0";
  if ($("#unifiedToggle")) $("#unifiedToggle").classList.toggle("on", !!on);
  if ($("#ui_unified")) $("#ui_unified").value = on ? "true" : "false";
  if (persist) { try { localStorage.setItem("sb_unified", on ? "1" : "0"); } catch {} }
  if ($("#timeline") && state.song) draw();
}
applyLook(getLook(), false);
applyUnified(getUnified(), false);
if ($("#lookPick")) $("#lookPick").onchange = e => applyLook(e.target.value, true);
if ($("#unifiedToggle")) $("#unifiedToggle").onclick = () => applyUnified(!getUnified(), true);

function cssVar(name, fallback = "") {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

async function api(path, opts = {}) {
  const o = {...opts};
  if (o.json !== undefined) { o.method = o.method || "POST"; o.headers = {"Content-Type": "application/json"}; o.body = JSON.stringify(o.json); delete o.json; }
  const r = await fetch(path, o);
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r;
}
function toast(msg, err = false) {
  const t = document.createElement("div"); t.className = "toast" + (err ? " err" : ""); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), err ? 7000 : 3500);
}
async function busy(btn, fn) {
  const old = btn.innerHTML; btn.disabled = true; btn.innerHTML = `<span class="spin"></span> ${old}`;
  try { return await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; btn.innerHTML = old; }
}
async function download(path, body) {
  const r = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {});
  if (!r.ok) { toast("Download failed", true); return; }
  const cd = r.headers.get("content-disposition") || ""; const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/);
  const a = document.createElement("a"); a.href = URL.createObjectURL(await r.blob()); a.download = m ? decodeURIComponent(m[1]) : "download"; a.click();
}

// ---------- timeline math (mirrors stagebuilder/timeline.py) ----------
function meterAt(meter, bar) { let n = 4, d = 4; for (const m of [...(meter||[])].sort((a,b)=>a.bar-b.bar)) if (m.bar <= bar) { n = m.num; d = m.den; } return [n, d]; }
const qpb = (n, d) => n * 4 / d;
function barToBeat(meter, bar) { let b = 0; const w = Math.floor(bar); for (let i = 0; i < w; i++) b += qpb(...meterAt(meter, i)); return b + (bar - w) * qpb(...meterAt(meter, w)); }
// display tempo: bar 1 tempo for a fixed song, the median for a dynamic-click map
function bpmOf(song) {
  const t = (song.tempo_map || [{bpm: 120}]).map(x => +x.bpm).sort((a, b) => a - b);
  return t.length > 1 ? +t[Math.floor(t.length / 2)].toFixed(2) : t[0];
}
function tempoMode(s) {
  if ((s.tempo_map || []).length > 1) return "follow";
  if (s.warp_tempo_map?.length) return "whole";
  return s.tempo_follow?.mode === "steady" ? "steady" : "fixed";
}
function dynLabel(s) {
  const m = tempoMode(s);
  return m === "follow" ? `FOLLOW · ${s.tempo_map.length} bars` : m === "whole" ? `WHOLE · ${s.tempo_map[0].bpm}` : m === "steady" ? "STEADY" : "FIXED";
}
function segs(song) {
  const s = [...(song.tempo_map || [{bar:0,bpm:120}])].sort((a,b)=>a.bar-b.bar).map(t => ({beat: barToBeat(song.meter, t.bar), bpm: +t.bpm}));
  if (s[0].beat > 0) s.unshift({beat: 0, bpm: s[0].bpm}); return s;
}
function beatToSec(sg, beat) {
  if (beat <= 0) return beat * 60 / sg[0].bpm; let t = 0;
  for (let i = 0; i < sg.length; i++) { const end = i + 1 < sg.length ? sg[i+1].beat : Infinity; if (beat <= end) return t + (beat - sg[i].beat) * 60 / sg[i].bpm; t += (end - sg[i].beat) * 60 / sg[i].bpm; }
  return t;
}
function barToAudioSec(song, bar) { return (+song.offset_sec || 0) + beatToSec(segs(song), barToBeat(song.meter, bar)); }
function audioSecToBar(song, sec) {
  let lo = -8, hi = 2000; for (let i = 0; i < 40; i++) { const mid = (lo + hi) / 2; if (barToAudioSec(song, mid) < sec) lo = mid; else hi = mid; } return lo;
}
function fmtSec(sec) {
  const s = Math.max(0, sec);
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  return `${String(m).padStart(2, "0")}:${r < 10 ? "0" : ""}${r.toFixed(1)}`;
}
function fmtBarBeat(song, barFloat) {
  if (barFloat < 0) return `CI ${Math.floor(barFloat)}`;
  const b = Math.floor(barFloat);
  const [n] = meterAt(song.meter, b);
  const beat = Math.floor((barFloat - b) * n) + 1;
  return `${b + 1}.${Math.min(n, Math.max(1, beat))}`;
}

// ---------- router ----------
const state = {songs: [], setlists: [], song: null, setlist: null, settings: null};
let songFilterQuery = "";
function renderSongList() {
  const q = songFilterQuery.trim().toLowerCase();
  const list = q ? state.songs.filter(s => (s.title || "").toLowerCase().includes(q) || (s.key || "").toLowerCase().includes(q)) : state.songs;
  $("#songList").innerHTML = list.map(s => `<div class="item" data-go="#song/${s.id}"><span class="nav-label">${esc(s.title)}</span><small>${esc(s.key||"")} ${s.tempo_map ? bpmOf(s) : ""}</small></div>`).join("") || `<div class="item muted">${q ? "No matches" : "No songs yet"}</div>`;
  markNav();
}
if ($("#songFilter")) $("#songFilter").oninput = e => { songFilterQuery = e.target.value; renderSongList(); };
async function refreshNav() {
  [state.songs, state.setlists] = await Promise.all([api("/api/songs"), api("/api/setlists")]);
  renderSongList();
  $("#setList").innerHTML = state.setlists.map(s => `<div class="item" data-go="#setlist/${s.id}"><span class="nav-label">${esc(s.name)}</span><small>${s.count}</small></div>`).join("") || `<div class="item muted">No setlists yet</div>`;
  markNav();
}
function markNav() { $$("nav .item").forEach(i => i.classList.toggle("on", i.dataset.go === location.hash)); }
document.addEventListener("click", e => { const g = e.target.closest("[data-go]"); if (g) location.hash = g.dataset.go; });
window.addEventListener("hashchange", route);
$("#newSong").onclick = async () => { const t = prompt("Song title"); if (!t) return; const s = await api("/api/songs", {json: {title: t}}); await refreshNav(); location.hash = "#song/" + s.id; };
$("#newSet").onclick = async () => { const t = prompt("Setlist name"); if (!t) return; const s = await api("/api/setlists", {json: {name: t}}); await refreshNav(); location.hash = "#setlist/" + s.id; };

async function route() {
  stopPlayback(); markNav();
  const [view, id] = location.hash.slice(1).split("/");
  if (!state.settings) {
    state.settings = await api("/api/settings");
    if (!localStorage.getItem("sb_look") && state.settings.ui_look) applyLook(state.settings.ui_look, false);
    if (!localStorage.getItem("sb_unified") && state.settings.ui_unified != null) applyUnified(!!state.settings.ui_unified, false);
  }
  try {
    if (view === "song") return songView(id);
    if (view === "setlist") return setlistView(id);
    if (view === "tools") return toolsView();
    if (view === "settings") return settingsView();
    if (view === "monitor") return monitorView();
    if (view === "charts") return chartsInfoView();
    homeView();
  } catch (e) { main.innerHTML = `<p class="note">${esc(e.message)}</p>`; }
}
function homeView() {
  main.innerHTML = `<div class="page-pad"><h2>Build the show</h2>
  <div class="transport-strip" style="border:1px solid var(--line);border-radius:6px;margin-bottom:14px">
    <div class="lcd-cell"><span class="lcd-lbl">Songs</span><span class="lcd-val acc">${state.songs.length}</span></div><div class="t-sep"></div>
    <div class="lcd-cell"><span class="lcd-lbl">Setlists</span><span class="lcd-val cyan">${state.setlists.length}</span></div><div class="t-sep"></div>
    <div class="lcd-cell"><span class="lcd-lbl">Sample Rate</span><span class="lcd-val">${state.settings?.sample_rate || 48000} Hz</span></div><div class="t-sep"></div>
    <div class="lcd-cell"><span class="lcd-lbl">Click Engine</span><span class="lcd-val">${esc((state.settings?.click_sound || "wood").toUpperCase())}</span></div>
  </div>
  <div class="home-steps">
    <div class="home-step"><div class="num">01 · Ingest</div>Make a song with <b>+</b> and drop stems (WAV, MP3, FLAC, zip, or a zipped Ableton project).</div>
    <div class="home-step"><div class="num">02 · Analyze &amp; Audit</div>Run <b>Analyze</b> for tempo, key, chords, sections, and BS.1770-4 LUFS / True Peak telemetry.</div>
    <div class="home-step"><div class="num">03 · Audition</div>Preview stems with live solo/mute, MONO/DIM/HPF monitor bus, studio click, and live metering.</div>
    <div class="home-step"><div class="num">04 · Export &amp; Sync</div>Export to Ableton Live with pre-built click, broadcast cues, LTC, patch clips, and iPad charts.</div>
  </div></div>`;
}

// ---------- Machined SVG Rotary Knob ----------
function mountKnob(container, {label = "", min = 0, max = 1, value = 0.7, def = value, size = 34, colorVar = "--acc", fmt = v => Math.round(v * 100) + "%", onChange = () => {}}) {
  let cur = Math.min(max, Math.max(min, value));
  const wrap = document.createElement("div");
  wrap.className = "px-knob";
  wrap.title = `${label}: drag up/down, scroll, or double-click to reset`;
  const uid = "k" + Math.random().toString(36).slice(2, 8);
  wrap.innerHTML = `${label ? `<span class="k-label">${esc(label)}</span>` : ""}
    <svg width="${size}" height="${size}" viewBox="0 0 44 44">
      <defs>
        <radialGradient id="${uid}" cx="35%" cy="28%" r="72%">
          <stop offset="0%" stop-color="#3a4354"/><stop offset="55%" stop-color="#1c222d"/><stop offset="100%" stop-color="#0d1016"/>
        </radialGradient>
      </defs>
      <g class="k-ticks"></g>
      <path class="k-track" fill="none" stroke="rgba(255,255,255,0.12)" stroke-width="2.6" stroke-linecap="round"/>
      <path class="k-arc" fill="none" stroke="var(${colorVar})" stroke-width="2.8" stroke-linecap="round"/>
      <circle cx="22" cy="22" r="13.5" fill="url(#${uid})" stroke="rgba(255,255,255,0.16)" stroke-width="1"/>
      <line class="k-ptr" x1="22" y1="22" x2="22" y2="11" stroke="#f2f5fa" stroke-width="2" stroke-linecap="round"/>
    </svg>
    <span class="k-val"></span>`;
  container.replaceChildren(wrap);

  const a0 = -225 * Math.PI / 180, a1 = 45 * Math.PI / 180;
  const pt = (r, a) => [22 + r * Math.cos(a), 22 + r * Math.sin(a)];
  const arcPath = (r, s, e) => {
    const [x1, y1] = pt(r, s), [x2, y2] = pt(r, e);
    const large = (e - s) > Math.PI ? 1 : 0;
    return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  };
  const ticksG = $(".k-ticks", wrap);
  let tSvg = "";
  for (let i = 0; i <= 14; i++) {
    const a = a0 + (i / 14) * (a1 - a0);
    const [x1, y1] = pt(19.2, a), [x2, y2] = pt(21.2, a);
    tSvg += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="rgba(255,255,255,0.22)" stroke-width="1"/>`;
  }
  ticksG.innerHTML = tSvg;
  $(".k-track", wrap).setAttribute("d", arcPath(16.8, a0, a1));

  const renderVal = () => {
    const p = (cur - min) / (max - min || 1);
    const ang = a0 + p * (a1 - a0);
    $(".k-arc", wrap).setAttribute("d", p > 0.005 ? arcPath(16.8, a0, ang) : "");
    const [px1, py1] = pt(4.5, ang), [px2, py2] = pt(12.2, ang);
    const ptr = $(".k-ptr", wrap);
    ptr.setAttribute("x1", px1.toFixed(2)); ptr.setAttribute("y1", py1.toFixed(2));
    ptr.setAttribute("x2", px2.toFixed(2)); ptr.setAttribute("y2", py2.toFixed(2));
    $(".k-val", wrap).textContent = fmt(cur);
  };
  const setVal = v => {
    const nv = Math.min(max, Math.max(min, v));
    if (Math.abs(nv - cur) < 1e-6) return;
    cur = nv; renderVal(); onChange(cur);
  };
  wrap.onmousedown = e => {
    e.preventDefault();
    const startY = e.clientY, startV = cur;
    const onMove = ev => {
      const sens = ev.shiftKey ? 450 : 120;
      setVal(startV + ((startY - ev.clientY) / sens) * (max - min));
    };
    const onUp = () => { window.removeEventListener("mousemove", onMove); window.removeEventListener("mouseup", onUp); };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };
  wrap.ondblclick = () => setVal(def);
  wrap.onwheel = e => { e.preventDefault(); setVal(cur - Math.sign(e.deltaY) * (max - min) * (e.shiftKey ? 0.01 : 0.04)); };
  renderVal();
  return {setVal, getVal: () => cur};
}

// ---------- song view ----------
let save_t = null;
let stemSolo = new Set(), stemGain = {}, groupGain = {}, groupSolo = new Set();
let clickGainVal = 0.7, masterGainVal = 0.95, hpfHz = 0, monoMode = false, dimMode = false, loopSection = false, songTab = "all";
const GROUP_COLORS = {Drums:"#f2ab42",Bass:"#ef8fb3",Keys:"#38d9f5",Guitars:"#6ec98a",Vocals:"#b58cf0",FX:"#6fa8ff",Guide:"#828fa2",Other:"#a4b0c2"};

function scheduleSave() { clearTimeout(save_t); save_t = setTimeout(saveSong, 500); }
async function saveSong() { const s = state.song; if (!s) return; state.song = await api("/api/songs/" + s.id, {method: "PUT", json: s}); refreshNav(); }

function fmtSpecMini(m) {
  const b = m?.bands;
  if (!b) return "";
  const h = v => Math.max(2, Math.round(Math.min(1, v * 2.2) * 14));
  const clash = m.sub_clash ? `<span class="clash-tag" title="Non-bass/drum stem has >=14% energy below 80 Hz — consider high-passing">Sub Clash</span>` : "";
  return `<span class="spec-mini" title="Spectral balance — Sub (<80Hz): ${Math.round(b.sub*100)}% · Low: ${Math.round(b.low*100)}% · Mid: ${Math.round(b.mid*100)}% · Air: ${Math.round(b.air*100)}%">
    <span style="height:${h(b.sub)}px;background:#ef5454"></span>
    <span style="height:${h(b.low)}px;background:#f2ab42"></span>
    <span style="height:${h(b.mid)}px;background:#38d9f5"></span>
    <span style="height:${h(b.air)}px;background:#b58cf0"></span>
  </span>${clash}`;
}

function fmtLufsBadge(m) {
  if (!m || m.integrated_lufs <= -100) return `<span class="lufs-badge">--</span>`;
  const hot = m.status === "HOT" || m.status === "CLIPPING" || m.true_peak_dbtp > -0.5;
  const trim = (hot && m.trim_db < -0.2) ? `<span class="trim-tag">Trim ${m.trim_db.toFixed(1)} dB</span>` : "";
  return `<div class="row" style="gap:4px;flex-wrap:wrap"><span class="lufs-badge${hot ? " hot" : ""}" title="${esc(m.status || "")} · Integrated LUFS / 4x True Peak (${m.clip_samples || 0} clips)">${m.integrated_lufs.toFixed(1)} <span class="tp">/ ${m.true_peak_dbtp.toFixed(1)} dBTP</span></span>${fmtSpecMini(m)}${trim}</div>`;
}

function applySongTab(tab) {
  songTab = tab;
  $$("#songTabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  $$("[data-pane]").forEach(el => {
    el.style.display = (tab === "all" || el.dataset.pane.split(" ").includes(tab)) ? "" : "none";
  });
  if ((tab === "all" || tab === "grid") && $("#timeline") && state.song) draw();
}

function renderGroupStrip() {
  const s = state.song, el = $("#groupStrip");
  if (!el || !s) return;
  const byGroup = {};
  s.stems.forEach((st, i) => {
    const g = st.group || "Other";
    (byGroup[g] = byGroup[g] || []).push({st, i});
  });
  const names = Object.keys(byGroup);
  if (!names.length) { el.innerHTML = ""; return; }
  const ldMap = s.loudness?.stems || {};
  el.innerHTML = names.map(g => {
    const items = byGroup[g];
    const allMuted = items.every(x => x.st.mute);
    const col = GROUP_COLORS[g] || "#d9a441";
    const hot = items.some(x => (ldMap[x.st.file]?.true_peak_dbtp ?? -100) > -0.5);
    return `<div class="group-slot${allMuted ? " muted-slot" : ""}" style="--slot-col:${col}">
      <div class="group-slot-info">
        <div class="group-slot-top">
          <span class="slot-dot"></span>
          <span class="group-name">${esc(g)}</span>
          <span class="muted mono" style="font-size:10px">${items.length}</span>
          ${hot ? `<span style="color:var(--bad);font-family:var(--mono);font-size:9.5px;font-weight:700">HOT</span>` : ""}
        </div>
        <div class="group-meta">
          <button type="button" class="flat-tog sm${allMuted ? "" : " on"}" data-gpwr="${esc(g)}" title="Enable / Mute ${esc(g)} group">${allMuted ? "OFF" : "ON"}</button>
          <button type="button" class="flat-tog sm${groupSolo.has(g) ? " on" : ""}" data-gsolo="${esc(g)}" title="Solo ${esc(g)} group">S</button>
        </div>
      </div>
      <div class="g-knob" data-gknob="${esc(g)}"></div>
    </div>`;
  }).join("");

  $$("[data-gpwr]", el).forEach(b => b.onclick = () => {
    const g = b.dataset.gpwr;
    const items = byGroup[g] || [];
    const targetMute = !items.every(x => x.st.mute);
    items.forEach(x => x.st.mute = targetMute);
    renderGroupStrip(); renderStems(); updateLiveStemGains(); scheduleSave();
  });
  $$("[data-gsolo]", el).forEach(b => b.onclick = () => {
    const g = b.dataset.gsolo;
    if (groupSolo.has(g)) groupSolo.delete(g); else groupSolo.add(g);
    renderGroupStrip(); updateLiveStemGains();
  });
  $$("[data-gknob]", el).forEach(slot => {
    const g = slot.dataset.gknob;
    const curDb = groupGain[g] ?? 0;
    mountKnob(slot, {
      min: -18, max: 6, value: curDb, def: 0, size: 32,
      fmt: v => `${v >= 0 ? "+" : ""}${v.toFixed(1)} dB`,
      onChange: v => { groupGain[g] = v; updateLiveStemGains(); },
    });
  });
}

let tapTimes = [];
function handleTapTempo() {
  const s = state.song; if (!s) return;
  const now = performance.now();
  if (tapTimes.length && now - tapTimes.at(-1) > 2200) tapTimes = [];
  tapTimes.push(now);
  if (tapTimes.length > 6) tapTimes.shift();
  if (tapTimes.length >= 2) {
    const diffs = [];
    for (let i = 1; i < tapTimes.length; i++) diffs.push(tapTimes[i] - tapTimes[i - 1]);
    const avgMs = diffs.reduce((a, b) => a + b, 0) / diffs.length;
    const bpm = Math.round((60000 / avgMs) * 2) / 2;
    if (bpm >= 40 && bpm <= 240) {
      s.tempo_map[0].bpm = bpm;
      fillGrid();
      const m = (s.meter || [{num:4,den:4}])[0];
      if ($("#teleBpm")) $("#teleBpm").textContent = `${bpm} · ${m.num}/${m.den}`;
      scheduleSave(); draw();
    }
  }
}

async function songView(id) {
  const s = state.song = await api("/api/songs/" + id);
  stemSolo = new Set(); groupSolo = new Set(); stemGain = {}; groupGain = {};
  tlZoom = 1; tapTimes = [];
  const presetsLib = await api("/api/presets");
  const bpm0 = (s.tempo_map?.length > 1 ? "≈" : "") + bpmOf(s);
  const m0 = (s.meter || [{num:4,den:4}])[0];
  const mixLd = s.loudness?.mix;
  main.innerHTML = `
  <div class="studio-bar">
    <div class="studio-id">
      <input class="title-inline" id="title" value="${esc(s.title)}">
      <input class="artist-inline" id="artist" placeholder="Artist" value="${esc(s.artist)}">
    </div>
    <div class="seg-tabs" id="songTabs">
      <button type="button" data-tab="all" class="on">All</button>
      <button type="button" data-tab="grid">Arrange</button>
      <button type="button" data-tab="stems">Mixer</button>
      <button type="button" data-tab="charts">Charts</button>
      <button type="button" data-tab="export">Export</button>
    </div>
  </div>

  <div class="transport-strip">
    <div class="t-group">
      <button class="primary" id="play" style="min-width:68px">▶ Play</button>
      <button type="button" class="flat-tog${loopSection ? " on" : ""}" id="loopBtn" title="Loop selected section (L)">Loop</button>
      <label class="flat-tog cyan on" id="clickPill"><input type="checkbox" id="withClick" checked hidden>Click</label>
      <button type="button" class="flat-tog${monoMode ? " on" : ""}" id="monoBtn" title="Sum to Mono for PA phase check">Mono</button>
      <button type="button" class="flat-tog${dimMode ? " on" : ""}" id="dimBtn" title="Dim monitor -12 dB">Dim</button>
    </div>
    <div class="t-sep"></div>
    <div class="t-group" style="gap:8px">
      <div id="clickKnob"></div>
      <div id="hpfKnob"></div>
      <div id="masterKnob"></div>
    </div>
    <div class="t-sep"></div>
    <div class="lcd-cell"><span class="lcd-lbl">Bar</span><span class="lcd-val acc" id="teleBar">1.1</span></div>
    <div class="lcd-cell"><span class="lcd-lbl">Time</span><span class="lcd-val" id="teleTime">00:00.0</span></div>
    <div class="lcd-cell"><span class="lcd-lbl">Tempo</span><span class="lcd-val" id="teleBpm">${bpm0} · ${m0.num}/${m0.den}</span></div>
    <div class="lcd-cell"><span class="lcd-lbl">Key</span><span class="lcd-val cyan" id="teleKey">${esc(s.key || "--")}</span></div>
    ${s.tempo_lock_pct != null ? `<div class="lcd-cell"><span class="lcd-lbl">Lock</span><span class="lcd-val">${s.tempo_lock_pct.toFixed(0)}%</span></div>` : ""}
    <div class="lcd-cell"><span class="lcd-lbl">LUFS / TP</span><span class="lcd-val${mixLd && mixLd.true_peak_dbtp > -0.5 ? " bad" : ""}" id="teleLufs">${mixLd && mixLd.integrated_lufs > -100 ? `${mixLd.integrated_lufs.toFixed(1)} / ${mixLd.true_peak_dbtp.toFixed(1)}` : "--"}</span></div>
    <div class="meter-block">
      <canvas id="specScope" width="88" height="28" title="Live FFT Spectrum"></canvas>
      <div class="meter-col">
        <canvas id="levelMeter" width="96" height="20" title="Stereo Peak/RMS Meter"></canvas>
        <div class="meter-scale"><span>-36</span><span>-18</span><span>-6</span><span>0</span></div>
      </div>
      <span class="clip-led" id="clipLed" title="Limiter / Clip"></span>
    </div>
  </div>

  <div class="workspace">
    <div class="arrange-panel" data-pane="grid">
      <div class="arrange-bar">
        <div class="row" style="gap:6px">
          <button class="primary" id="analyze">Analyze</button>
          <label class="flat-tog on" id="lblATempo"><input type="checkbox" id="aTempo" checked hidden>Grid</label>
          <label class="flat-tog on" id="lblAKey"><input type="checkbox" id="aKey" checked hidden>Key</label>
          <label class="flat-tog on" id="lblAChords"><input type="checkbox" id="aChords" checked hidden>Chords</label>
          <button id="addSec">+ Section</button>
        </div>
        <div class="row" style="gap:4px">
          <span class="muted" style="font-size:10px;text-transform:uppercase;letter-spacing:.08em;margin-right:4px">Zoom</span>
          <button class="flat-tog sm on" data-z="1">1×</button>
          <button class="flat-tog sm" data-z="2">2×</button>
          <button class="flat-tog sm" data-z="4">4×</button>
          <button class="flat-tog sm" data-z="8">8×</button>
        </div>
      </div>
      <div id="notes"></div>
      <div class="timeline-scroll" id="tlScroll"><canvas id="timeline"></canvas></div>
      <div class="param-rail">
        <div class="param-cell"><label>Tempo</label><div class="row" style="gap:4px"><input id="bpm" type="number" step="0.01" class="mono" style="width:74px"><button data-t="0.5">½</button><button data-t="2">×2</button><button id="tapBtn" title="Tap tempo">TAP</button></div></div>
        <div class="param-cell"><label>Meter</label><select id="meter">${["4/4","3/4","6/8","2/4","5/4","7/8","12/8"].map(m=>`<option>${m}</option>`).join("")}</select></div>
        <div class="param-cell"><label>Key</label><div class="row" style="gap:4px"><select id="key"><option value="">?</option>${KEYS.map(k=>`<option>${k}</option>`).join("")}</select><button id="rel" title="Relative major/minor">rel</button></div></div>
        <div class="param-cell"><label>Bar 1 Offset (sec)</label><div class="row" style="gap:4px"><input id="off" type="number" step="0.001" class="mono" style="width:82px"><button data-n="-0.01">-10ms</button><button data-n="0.01">+10ms</button><button data-nb="-1">-1b</button><button data-nb="1">+1b</button><button id="snapBar1" title="Lock Bar 1 to nearest transient">Snap</button></div></div>
        <div class="param-cell"><label>Tempo Mode</label><button id="dynClick" title="WHOLE: one whole-number BPM, stems warped onto it. FOLLOW: tempo follows the drummer bar by bar, stems untouched. FIXED: one tempo, no beat map. Click to cycle.">${dynLabel(s)}</button></div>
        <div class="param-cell"><label>Click</label><select id="mult"><option value="0.5">Half</option><option value="1">Normal</option><option value="2">Double</option></select></div>
        <div class="param-cell"><label>Count-in</label><input id="ci" type="number" min="0" max="8" class="mono" style="width:52px" placeholder="${state.settings.count_in_bars}"></div>
        <div class="param-cell"><label>LTC Start</label><input id="ltc" class="mono" placeholder="auto" style="width:94px"></div>
      </div>
      <div id="secEdit"></div>
    </div>

    <div id="groupStrip" class="group-strip" data-pane="grid stems"></div>

    <div class="card" data-pane="stems">
      <div class="card-head">
        <h3>Stems &amp; Metering</h3>
        <span class="card-sub">BS.1770-4 LUFS · 4× True Peak · 4-Band Spectral Balance</span>
      </div>
      <div class="drop" id="drop">Drop stems, a zip, or a zipped Ableton project here, or <a href="#" id="pick">choose files</a>
        <input type="file" id="files" multiple hidden accept=".wav,.aif,.aiff,.mp3,.flac,.m4a,.zip"></div>
      <div class="row" style="margin-top:8px"><input id="link" placeholder="Paste Dropbox, Google Drive or OneDrive share link" style="flex:1"><button id="linkGo">Pull stems</button>
        <button id="scanLufs">Measure LUFS</button></div>
      <div class="table-wrap" style="margin-top:10px"><table id="stems"></table></div>
    </div>

    <div class="card" data-pane="charts">
      <div class="card-head"><h3>Patch Changes</h3><span class="card-sub">MIDI Bank/Program clips per keyboard track</span></div>
      <div class="table-wrap"><table id="presets"></table></div>
      <div class="row" style="margin-top:8px"><button id="addPreset">Add patch change</button>
        <select id="fromLib"><option value="">From preset library…</option>${presetsLib.map((p,i)=>`<option value="${i}">${esc(p.device)}: ${esc(p.name)}</option>`).join("")}</select></div>
    </div>
    <div class="card" data-pane="charts">
      <div class="card-head"><h3>Lyrics</h3><span class="card-sub">Headings like [Verse 1] auto-place across sections</span></div>
      <textarea id="lyr" rows="7" style="width:100%">${esc(s.lyrics_text || "")}</textarea>
      <div class="row" style="margin-top:8px"><button id="placeLyr">Place lyrics</button><span class="muted">${(s.lyrics||[]).length} timed lines</span></div>
    </div>
    <div class="card" data-pane="charts">
      <div class="card-head"><h3>Chords</h3><span class="card-sub">One per line: bar.beat chord (e.g. 5.1 Ab)</span></div>
      <textarea id="chords" rows="6" style="width:100%" class="mono"></textarea>
      <div class="row" style="margin-top:8px"><button id="saveChords">Save chords</button></div>
    </div>
    <div class="card" data-pane="export">
      <div class="card-head"><h3>Export</h3><span class="card-sub">Ableton Live set, ChordPro, .lrc lyrics, and .als round-trip</span></div>
      <div class="row">
        <button class="primary" id="exp">Export song to Ableton</button>
        <button id="cho">ChordPro chart</button><button id="lrc">Lyrics .lrc</button><button id="lj">Lyrics JSON</button>
        <button id="reimport">Update from edited .als</button><input type="file" id="alsFile" hidden accept=".als,.zip">
        <button class="danger" id="del">Delete song</button>
      </div><div id="expOut" style="margin-top:8px"></div>
    </div>
    <div class="card" data-pane="export"><div class="card-head"><h3>Versions</h3><span class="card-sub">Automatic local snapshots before every save</span></div><div id="versions"></div></div>
  </div>`;

  // Sync flat analyze toggle switches
  [["aTempo", "lblATempo"], ["aKey", "lblAKey"], ["aChords", "lblAChords"]].forEach(([cid, lid]) => {
    const cb = $("#" + cid), lb = $("#" + lid);
    if (cb && lb) cb.onchange = () => lb.classList.toggle("on", cb.checked);
  });

  // Mount compact machined rotary knobs in the transport strip
  mountKnob($("#clickKnob"), {
    label: "Click", min: 0, max: 1, value: clickGainVal, def: 0.7, size: 26, colorVar: "--acc2",
    fmt: v => Math.round(v * 100) + "%",
    onChange: v => { clickGainVal = v; if (clickGainNode && $("#withClick")?.checked) clickGainNode.gain.value = v; },
  });
  mountKnob($("#masterKnob"), {
    label: "Out", min: 0, max: 1.25, value: masterGainVal, def: 0.95, size: 26, colorVar: "--acc",
    fmt: v => v <= 0.005 ? "-inf" : `${(20 * Math.log10(v)).toFixed(1)} dB`,
    onChange: v => { masterGainVal = v; updateMonitorBus(); },
  });
  mountKnob($("#hpfKnob"), {
    label: "HPF", min: 0, max: 160, value: hpfHz, def: 0, size: 26, colorVar: "--acc2",
    fmt: v => v < 25 ? "Off" : `${Math.round(v)} Hz`,
    onChange: v => { hpfHz = v < 25 ? 0 : Math.round(v); updateMonitorBus(); },
  });
  $("#monoBtn").onclick = () => { monoMode = !monoMode; $("#monoBtn").classList.toggle("on", monoMode); updateMonitorBus(); };
  $("#dimBtn").onclick = () => { dimMode = !dimMode; $("#dimBtn").classList.toggle("on", dimMode); updateMonitorBus(); };

  // Workspace tabs
  $$("#songTabs button").forEach(b => b.onclick = () => applySongTab(b.dataset.tab));
  applySongTab(songTab);

  const set = (k, v) => { s[k] = v; scheduleSave(); };
  $("#title").onchange = e => set("title", e.target.value);
  $("#artist").onchange = e => set("artist", e.target.value);
  fillGrid();
  const updateTeleMeta = () => {
    const m = (s.meter || [{num:4,den:4}])[0];
    if ($("#teleBpm")) $("#teleBpm").textContent = `${s.tempo_map.length > 1 ? "≈" : ""}${bpmOf(s)} · ${m.num}/${m.den}`;
    if ($("#dynClick")) $("#dynClick").textContent = dynLabel(s);
    if ($("#teleKey")) $("#teleKey").textContent = s.key || "--";
  };
  $("#bpm").onchange = e => {
    // typing a tempo locks the song to it; with a beat map the stems still warp onto it
    if (s.tempo_map.length > 1) { s.tempo_map = [{bar: 0, bpm: +e.target.value}]; s.tempo_follow = {...(s.tempo_follow || {}), mode: "whole"}; toast("Locked to one tempo; stems warp onto it"); }
    else s.tempo_map[0].bpm = +e.target.value;
    updateTeleMeta(); scheduleSave(); draw();
  };
  $("#dynClick").onclick = e => busy(e.target, async () => {
    // cycle WHOLE -> FOLLOW -> FIXED -> WHOLE
    const next = {whole: "follow", follow: "fixed", fixed: "whole", steady: "fixed"}[tempoMode(s)];
    const r = await api(`/api/songs/${s.id}/tempo-mode`, {json: {mode: next}});
    for (const k of ["tempo_map", "warp_tempo_map", "offset_sec", "tempo_follow"]) { if (k in r) s[k] = r[k]; else delete s[k]; }
    state.song = s; fillGrid(); updateTeleMeta(); draw();
    const m = tempoMode(s);
    toast(m === "follow" ? `Follow: tempo rides the drummer (${s.tempo_map.length} bars), stems untouched`
      : m === "whole" ? `Whole: ${s.tempo_map[0].bpm} BPM, stems warped onto it` : m === "steady" ? "Steady groove: one tempo already fits" : "Fixed: one tempo, no beat map");
  });
  $$("[data-t]").forEach(b => b.onclick = () => { s.tempo_map.forEach(t => t.bpm = +(t.bpm * +b.dataset.t).toFixed(3)); halveDoubleSections(+b.dataset.t); fillGrid(); updateTeleMeta(); scheduleSave(); draw(); });
  $("#tapBtn").onclick = handleTapTempo;
  $("#meter").onchange = e => { const [n, d] = e.target.value.split("/").map(Number); s.meter = [{bar: 0, num: n, den: d}]; updateTeleMeta(); scheduleSave(); draw(); };
  $("#key").onchange = e => { set("key", e.target.value); updateTeleMeta(); };
  $("#rel").onclick = () => { if (RELATIVE[s.key]) { s.key = RELATIVE[s.key]; $("#key").value = s.key; updateTeleMeta(); scheduleSave(); } };
  $("#mult").onchange = e => set("click_mult", +e.target.value);
  $("#ci").onchange = e => set("count_in_bars", e.target.value === "" ? null : +e.target.value);
  $("#off").onchange = e => { s.offset_sec = +e.target.value; scheduleSave(); draw(); };
  $$("[data-n]").forEach(b => b.onclick = () => { s.offset_sec = Math.max(0, +(+s.offset_sec + +b.dataset.n).toFixed(4)); fillGrid(); scheduleSave(); draw(); });
  $$("[data-nb]").forEach(b => b.onclick = () => { s.offset_sec = Math.max(0, +(+s.offset_sec + +b.dataset.nb * 60 / s.tempo_map[0].bpm).toFixed(4)); fillGrid(); scheduleSave(); draw(); });
  $("#snapBar1").onclick = e => busy(e.target, async () => {
    const r = await api(`/api/songs/${s.id}/snap-bar1`, {json: {offset_sec: +s.offset_sec || 0}});
    if (r.snapped) { s.offset_sec = r.offset_sec; fillGrid(); draw(); toast(`Bar 1 locked to transient (${r.delta_ms >= 0 ? "+" : ""}${r.delta_ms} ms)`); }
    else toast("No transient found within ±150 ms", true);
  });
  $("#ltc").onchange = e => set("ltc_start", e.target.value || null);

  // click & loop toggles
  $("#withClick").onchange = e => {
    $("#clickPill").classList.toggle("on", e.target.checked);
    if (clickGainNode) clickGainNode.gain.value = e.target.checked ? clickGainVal : 0;
  };
  $("#loopBtn").onclick = () => {
    if (!loopSection && selSection == null && s.sections.length) {
      const curBar = playing ? audioSecToBar(s, playPos()) : 0;
      const idx = s.sections.findIndex(x => curBar >= x.start_bar && curBar < x.start_bar + x.bars);
      selSection = idx >= 0 ? idx : 0;
      editSection();
    }
    loopSection = !loopSection;
    $("#loopBtn").classList.toggle("on", loopSection);
    draw();
  };

  // zoom controls
  $$("[data-z]").forEach(b => b.onclick = () => {
    tlZoom = +b.dataset.z;
    $$("[data-z]").forEach(x => x.classList.toggle("on", +x.dataset.z === tlZoom));
    draw();
  });

  // stems
  const drop = $("#drop");
  $("#pick").onclick = e => { e.preventDefault(); $("#files").click(); };
  $("#files").onchange = e => uploadStems(e.target.files);
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); uploadStems(e.dataTransfer.files); };
  $("#linkGo").onclick = e => busy(e.target, async () => { await api(`/api/songs/${s.id}/stems/link`, {json: {url: $("#link").value}}); toast("Stems pulled"); songView(s.id); });
  $("#scanLufs").onclick = e => busy(e.target, async () => {
    const ld = await api(`/api/songs/${s.id}/loudness?refresh=1`);
    s.loudness = ld;
    renderGroupStrip(); renderStems(); updateMixLufs(ld);
    toast("BS.1770-4 loudness & true peak measured");
  });
  renderGroupStrip();
  renderStems();
  if (!s.loudness && s.stems.length) {
    api(`/api/songs/${s.id}/loudness`).then(ld => {
      if (state.song?.id !== s.id) return;
      s.loudness = ld; renderGroupStrip(); renderStems(); updateMixLufs(ld);
    }).catch(() => {});
  }

  // analysis
  $("#analyze").onclick = e => busy(e.target, async () => {
    const want = []; if ($("#aTempo").checked) want.push("tempo", "sections"); if ($("#aKey").checked) want.push("key"); if ($("#aChords").checked) want.push("chords");
    state.song = await api(`/api/songs/${s.id}/analyze`, {json: {want}}); toast("Analysis done. Check the grid before exporting."); songView(s.id);
  });
  $("#notes").innerHTML = (s.analysis_notes || []).map(n => `<div class="note">${esc(n)}</div>`).join("");
  setupTimeline();
  drawIdleMeter();
  drawIdleScope();
  $("#play").onclick = () => playing ? stopPlayback() : playFrom(selSection != null ? s.sections[selSection].start_bar : 0);
  $("#addSec").onclick = () => { const last = s.sections.at(-1); s.sections.push({name: "Section", start_bar: last ? last.start_bar + last.bars : 0, bars: 8, cue: true, loop: false}); scheduleSave(); draw(); };

  // presets
  renderPresets();
  $("#addPreset").onclick = () => { s.presets.push({device: "Rev2", bar: "start", program: 0, bank_msb: -1, bank_lsb: -1, name: ""}); renderPresets(); scheduleSave(); };
  $("#fromLib").onchange = e => { const p = presetsLib[+e.target.value]; if (p) { s.presets.push({...p, bar: "start"}); renderPresets(); scheduleSave(); } e.target.value = ""; };

  // lyrics & chords
  $("#placeLyr").onclick = e => busy(e.target, async () => { state.song = await api(`/api/songs/${s.id}/lyrics`, {json: {text: $("#lyr").value}}); toast(`${state.song.lyrics.length} lines placed`); songView(s.id); });
  $("#chords").value = chordsToText(s);
  $("#saveChords").onclick = () => { s.chords = textToChords(s, $("#chords").value); scheduleSave(); draw(); toast("Chords saved"); };

  // export
  $("#exp").onclick = e => busy(e.target, async () => { await saveSong(); const r = await api(`/api/songs/${s.id}/export`, {method: "POST"}); showExport(r.path, "#expOut"); });
  $("#cho").onclick = () => download(`/api/songs/${s.id}/chordpro`);
  $("#lrc").onclick = () => download(`/api/songs/${s.id}/lyrics.lrc`);
  $("#lj").onclick = () => download(`/api/songs/${s.id}/lyrics.json`);
  $("#reimport").onclick = () => $("#alsFile").click();
  $("#alsFile").onchange = e => importAls(e.target.files[0]);
  $("#del").onclick = async () => { if (!confirm(`Delete "${s.title}"? It moves to the library's .trash folder.`)) return; await api("/api/songs/" + s.id, {method: "DELETE"}); await refreshNav(); location.hash = ""; };
  versionsPanel("song", s.id, $("#versions"));
}

function updateMixLufs(ld) {
  const el = $("#teleLufs");
  if (!el || !ld?.mix) return;
  const m = ld.mix;
  if (m.integrated_lufs <= -100) { el.textContent = "--"; el.classList.remove("bad"); return; }
  el.textContent = `${m.integrated_lufs.toFixed(1)} / ${m.true_peak_dbtp.toFixed(1)}`;
  el.classList.toggle("bad", m.true_peak_dbtp > -0.5);
}
function fillGrid() {
  const s = state.song; $("#bpm").value = bpmOf(s); const m = (s.meter || [{num:4,den:4}])[0]; $("#meter").value = `${m.num}/${m.den}`;
  $("#key").value = s.key || ""; $("#mult").value = String(s.click_mult || 1); $("#ci").value = s.count_in_bars ?? ""; $("#off").value = s.offset_sec; $("#ltc").value = s.ltc_start || "";
}
function halveDoubleSections(f) {
  for (const x of state.song.sections) { x.start_bar = Math.round(x.start_bar * f); x.bars = Math.max(1, Math.round(x.bars * f)); }
  for (const c of state.song.chords || []) c.beat *= f; for (const l of state.song.lyrics || []) l.beat *= f;
}
async function uploadStems(files) {
  const s = state.song; const fd = new FormData(); for (const f of files) fd.append("files", f);
  const isAls = [...files].some(f => f.name.endsWith(".als"));
  if (isAls) return importAls(files[0]);
  toast(`Uploading ${files.length} file(s)...`);
  try {
    const r = await api(`/api/songs/${s.id}/stems`, {method: "POST", body: fd});
    if (r.created) { toast("That zip was an Ableton project: imported it as a new song"); await refreshNav(); location.hash = "#song/" + r.created[0]; return; }
    if (r.updated) { toast(`Updated ${r.updated.length} song(s) from the Ableton set`); return route(); }
    toast(`${r.added.length} stem(s) added`); songView(s.id);
  } catch (e) { toast(e.message, true); }
}
async function importAls(file) {
  const fd = new FormData(); fd.append("files", file);
  try {
    const r = await api("/api/import/ableton", {method: "POST", body: fd});
    if (r.updated) { toast(`Updated ${r.updated.length} song(s) from the set`); route(); }
    else { toast("Imported the Live project as a new song"); await refreshNav(); location.hash = "#song/" + r.created[0]; }
  } catch (e) { toast(e.message, true); }
}

function updateLiveStemGains() {
  const s = state.song; if (!s) return;
  const anyStemSolo = stemSolo.size > 0;
  const anyGroupSolo = groupSolo.size > 0;
  for (const [idx, gNode] of Object.entries(stemGainNodes)) {
    const i = +idx;
    const st = s.stems[i];
    if (!st) continue;
    const gName = st.group || "Other";
    const audible = anyStemSolo ? stemSolo.has(i) : anyGroupSolo ? groupSolo.has(gName) : !st.mute;
    const gLin = Math.pow(10, (groupGain[gName] ?? 0) / 20);
    gNode.gain.value = audible ? (stemGain[i] ?? 1.0) * gLin : 0.0;
  }
}

function renderStems() {
  const s = state.song; const groups = state.settings.groups.map(g => g.name);
  const ldMap = s.loudness?.stems || {};
  $("#stems").innerHTML = `<tr><th>Stem</th><th>Shown as</th><th>Group</th><th>Audition</th><th>LUFS / dBTP</th><th></th></tr>` + s.stems.map((st, i) => `
    <tr>
      <td class="mono" style="font-size:12px">${esc(st.file)}</td>
      <td><input data-i="${i}" data-k="display_name" value="${esc(st.display_name || st.name)}"></td>
      <td><select data-i="${i}" data-k="group">${groups.map(g => `<option ${g === st.group ? "selected" : ""}>${g}</option>`).join("")}</select></td>
      <td>
        <div class="row" style="gap:5px;flex-wrap:nowrap">
          <button type="button" class="flat-tog sm${stemSolo.has(i) ? " on" : ""}" data-solo="${i}" title="Solo in preview">S</button>
          <button type="button" class="flat-tog sm mute${st.mute ? " on" : ""}" data-mute="${i}" title="Mute in preview and Ableton export">M</button>
          <input type="range" min="0" max="1.4" step="0.05" value="${stemGain[i] ?? 1.0}" data-trim="${i}" style="width:58px" title="Preview level trim">
        </div>
      </td>
      <td>${fmtLufsBadge(ldMap[st.file])}</td>
      <td style="white-space:nowrap"><a href="/api/songs/${s.id}/audio/${encodeURIComponent(st.file)}" download="${esc(st.file)}"><button type="button" title="Download this stem">⬇</button></a> <button data-ref="${i}" title="Use as the reference mix on a muted REF track">Ref</button> <button data-rm="${i}" class="danger">✕</button></td>
    </tr>`).join("")
    + (s.reference ? `<tr><td colspan="6" class="muted">Reference mix: ${esc(s.reference)}</td></tr>` : "");
  $$("#stems [data-k]").forEach(el => el.onchange = () => { const st = s.stems[+el.dataset.i]; st[el.dataset.k] = el.type === "checkbox" ? el.checked : el.value; scheduleSave(); });
  $$("#stems [data-mute]").forEach(b => b.onclick = () => { const i = +b.dataset.mute; s.stems[i].mute = !s.stems[i].mute; b.classList.toggle("on", s.stems[i].mute); updateLiveStemGains(); scheduleSave(); });
  $$("#stems [data-solo]").forEach(b => b.onclick = () => { const i = +b.dataset.solo; if (stemSolo.has(i)) stemSolo.delete(i); else stemSolo.add(i); b.classList.toggle("on", stemSolo.has(i)); updateLiveStemGains(); });
  $$("#stems [data-trim]").forEach(r => r.oninput = () => { stemGain[+r.dataset.trim] = +r.value; updateLiveStemGains(); });
  $$("#stems [data-rm]").forEach(b => b.onclick = () => { s.stems.splice(+b.dataset.rm, 1); scheduleSave(); renderStems(); });
  $$("#stems [data-ref]").forEach(b => b.onclick = async () => { state.song = await api(`/api/songs/${s.id}/stems/${b.dataset.ref}/reference`, {method: "POST"}); songView(s.id); });
}

function renderPresets() {
  const s = state.song;
  $("#presets").innerHTML = `<tr><th>Keyboard</th><th>At bar</th><th>Bank MSB</th><th>Bank LSB</th><th>Program (1-128)</th><th>Name</th><th></th></tr>` + s.presets.map((p, i) => `
    <tr><td><input data-i="${i}" data-k="device" value="${esc(p.device)}"></td><td><input data-i="${i}" data-k="bar" class="mono" value="${p.bar === "start" || p.bar == null ? "start" : (+p.bar + 1)}"></td>
    <td><input type="number" class="mono" data-i="${i}" data-k="bank_msb" value="${p.bank_msb}"></td><td><input type="number" class="mono" data-i="${i}" data-k="bank_lsb" value="${p.bank_lsb}"></td>
    <td><input type="number" class="mono" min="1" max="128" data-i="${i}" data-k="program" value="${p.program + 1}"></td><td><input data-i="${i}" data-k="name" value="${esc(p.name || "")}"></td>
    <td style="white-space:nowrap"><button data-save="${i}" title="Save to preset library">★</button> <button data-rm="${i}" class="danger">✕</button></td></tr>`).join("");
  $$("#presets [data-k]").forEach(el => el.onchange = () => {
    const p = s.presets[+el.dataset.i], k = el.dataset.k, v = el.value;
    p[k] = k === "bar" ? (v === "start" || v === "" ? "start" : Math.max(0, +v - 1)) : k === "program" ? Math.min(127, Math.max(0, +v - 1)) : k.startsWith("bank") ? +v : v;
    scheduleSave();
  });
  $$("#presets [data-rm]").forEach(b => b.onclick = () => { s.presets.splice(+b.dataset.rm, 1); renderPresets(); scheduleSave(); });
  $$("#presets [data-save]").forEach(b => b.onclick = async () => { const lib = await api("/api/presets"); const p = {...s.presets[+b.dataset.save]}; delete p.bar; lib.push(p); await api("/api/presets", {method: "PUT", json: lib}); toast("Saved to preset library"); });
}
function chordsToText(s) {
  const qq = qpb(...meterAt(s.meter, 0));
  return (s.chords || []).map(c => `${Math.floor(c.beat / qq) + 1}.${+(c.beat % qq + 1).toFixed(2)} ${c.chord}`).join("\n");
}
function textToChords(s, txt) {
  const out = [];
  for (const line of txt.split("\n")) { const m = line.trim().match(/^(\d+)(?:\.(\d+(?:\.\d+)?))?\s+(\S+)/); if (!m) continue;
    out.push({beat: barToBeat(s.meter, +m[1] - 1) + (m[2] ? +m[2] - 1 : 0), chord: m[3]}); }
  return out.sort((a, b) => a.beat - b.beat);
}
function showExport(path, sel) {
  $(sel).innerHTML = `<div class="row"><span class="muted mono" style="font-size:12px">${esc(path)}</span><button id="rev">Show in Finder</button><button id="openLive" class="primary">Open in Live</button></div>`;
  $("#rev").onclick = () => api("/api/reveal", {json: {path}});
  $("#openLive").onclick = () => api("/api/open-in-live", {json: {path}});
}

// ---------- Recessed OLED Timeline Canvas ----------
let peaks = [], rmsPeaks = [], selSection = null, drag = null, tlZoom = 1, hoverInfo = null;
const SEC_COLORS = {Intro:"#4b6289",Verse:"#2d7d6e",Pre:"#6a5c9e",Chorus:"#c57b28",Bridge:"#824f9c",Vamp:"#9e485c",Outro:"#4b6289",Tag:"#667e3b"};
const secColor = n => SEC_COLORS[n.split(/[\s-]/)[0]] || "#4f5b6a";

async function setupTimeline() {
  const s = state.song; const c = $("#timeline");
  if (s.stems.length) {
    const data = await api(`/api/songs/${s.id}/peaks?points=1600&detail=1`);
    if (Array.isArray(data)) { peaks = data; rmsPeaks = data.map(v => v * 0.55); }
    else { peaks = data.peak || []; rmsPeaks = data.rms || []; }
  } else { peaks = []; rmsPeaks = []; }

  c.onmousedown = e => {
    const {bar, edge} = hit(e); if (edge != null) { drag = {i: edge}; return; }
    if (e.shiftKey) return playFrom(Math.max(0, Math.floor(bar)));
    selSection = s.sections.findIndex(x => bar >= x.start_bar && bar < x.start_bar + x.bars); if (selSection < 0) selSection = null; draw(); editSection();
  };
  c.ondblclick = e => { const {bar} = hit(e); playFrom(Math.max(0, Math.floor(bar))); };
  c.onmousemove = e => {
    const h = hit(e); c.style.cursor = h.edge != null || drag ? "ew-resize" : "crosshair";
    const r = c.getBoundingClientRect();
    hoverInfo = {px: e.clientX - r.left, sec: h.sec, bar: h.bar};
    if (drag) {
      const b = Math.round(h.bar); const cur = s.sections[drag.i], prev = s.sections[drag.i - 1];
      const minB = prev ? prev.start_bar + 1 : 0, maxB = cur.start_bar + cur.bars - 1; const nb = Math.min(maxB, Math.max(minB, b));
      const delta = nb - cur.start_bar; if (delta) { cur.start_bar = nb; cur.bars -= delta; if (prev) prev.bars += delta; }
    }
    if (!playing) draw();
  };
  c.onmouseleave = () => { hoverInfo = null; if (!playing) draw(); };
  window.onmouseup = () => { if (drag) { drag = null; scheduleSave(); editSection(); } };
  window.onresize = draw; draw();
}

function geom() {
  const s = state.song, c = $("#timeline"), wrap = $("#tlScroll");
  const baseW = Math.max(300, (wrap ? wrap.clientWidth - 14 : c.clientWidth));
  const w = Math.round(baseW * tlZoom);
  c.style.width = w + "px";
  const dur = Math.max(s.duration_sec || 0, barToAudioSec(s, Math.max(4, ...s.sections.map(x => x.start_bar + x.bars))) + 1);
  return {c, w, h: c.clientHeight, dur, x: sec => sec / dur * w};
}
function hit(e) {
  const s = state.song, g = geom(); const r = g.c.getBoundingClientRect(); const px = e.clientX - r.left;
  const sec = px / g.w * g.dur; const bar = audioSecToBar(s, sec);
  let edge = null; s.sections.forEach((x, i) => { if (i > 0 && Math.abs(g.x(barToAudioSec(s, x.start_bar)) - px) < 6 && e.clientY - r.top < 42) edge = i; });
  return {sec, bar, edge};
}
function rrect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath(); ctx.moveTo(x + rr, y); ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr); ctx.arcTo(x, y + h, x, y, rr); ctx.arcTo(x, y, x + w, y, rr); ctx.closePath();
}

function draw() {
  const s = state.song; if (!s || !$("#timeline")) return;
  const g = geom(); const c = g.c, dpr = devicePixelRatio || 1;
  c.width = g.w * dpr; c.height = g.h * dpr; const ctx = c.getContext("2d"); ctx.scale(dpr, dpr);
  const acc = cssVar("--acc", "#f2ab42"), acc2 = cssVar("--acc2", "#38d9f5");
  const well = cssVar("--well", "#05070b");
  const secTop = 4, secH = 32, waveTop = 42, chordH = 24, waveBot = g.h - chordH, waveH = waveBot - waveTop;
  const mid = waveTop + waveH / 2;

  ctx.fillStyle = well; ctx.fillRect(0, 0, g.w, g.h);

  // Subtle OLED reference lines
  ctx.strokeStyle = "rgba(255,255,255,0.05)"; ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, mid); ctx.lineTo(g.w, mid);
  ctx.moveTo(0, waveTop + waveH * 0.25); ctx.lineTo(g.w, waveTop + waveH * 0.25);
  ctx.moveTo(0, waveTop + waveH * 0.75); ctx.lineTo(g.w, waveTop + waveH * 0.75);
  ctx.moveTo(0, waveBot); ctx.lineTo(g.w, waveBot);
  ctx.stroke();

  // Dual-layer waveform: outer peak envelope + bright RMS core
  const pdur = s.duration_sec || g.dur;
  if (peaks.length) {
    const bw = Math.max(1.1, g.w / peaks.length);
    ctx.fillStyle = "rgba(130, 160, 195, 0.34)";
    for (let i = 0; i < peaks.length; i++) {
      const x = g.x(i / peaks.length * pdur);
      const hh = peaks[i] * (waveH - 8) / 2;
      ctx.fillRect(x, mid - hh, bw, hh * 2);
    }
    ctx.fillStyle = acc2; ctx.globalAlpha = 0.55;
    for (let i = 0; i < rmsPeaks.length; i++) {
      const x = g.x(i / rmsPeaks.length * pdur);
      const hh = rmsPeaks[i] * (waveH - 8) / 2;
      ctx.fillRect(x, mid - hh, bw, hh * 2);
    }
    ctx.globalAlpha = 1;
  }

  // Bar & phrase grid lines
  const lastBar = Math.ceil(audioSecToBar(s, g.dur));
  for (let b = 0; b <= lastBar; b++) {
    const x = g.x(barToAudioSec(s, b)); if (x < 0) continue;
    const phrase = b % 4 === 0;
    ctx.fillStyle = phrase ? "rgba(255,255,255,0.16)" : "rgba(255,255,255,0.05)";
    ctx.fillRect(x, waveTop, 1, waveH);
    if (phrase || tlZoom >= 4) {
      ctx.fillStyle = phrase ? "#8a98ad" : "#535f70";
      ctx.font = "10px ui-monospace, Menlo, monospace";
      ctx.fillText(String(b + 1), x + 3, waveTop + 11);
    }
  }

  // Chord lane along OLED bottom
  if ((s.chords || []).length) {
    const sg = segs(s); const off = +s.offset_sec || 0;
    ctx.fillStyle = "rgba(255,255,255,0.03)";
    ctx.fillRect(0, waveBot, g.w, chordH);
    let lastX = -100;
    ctx.font = "600 11px ui-monospace, Menlo, monospace";
    for (const ch of s.chords) {
      if (ch.chord === "N.C.") continue;
      const x = g.x(off + beatToSec(sg, ch.beat));
      if (x - lastX < 34) continue;
      ctx.fillStyle = acc;
      ctx.fillText(ch.chord, x + 2, g.h - 7);
      lastX = x;
    }
  }

  // Matte studio section blocks with subtle top 2px color key (no loud neon blocks)
  s.sections.forEach((x, i) => {
    const a = g.x(barToAudioSec(s, x.start_bar)), b = g.x(barToAudioSec(s, x.start_bar + x.bars));
    const sw = Math.max(4, b - a - 2);
    const active = i === selSection;
    const col = secColor(x.name);
    rrect(ctx, a + 1, secTop, sw, secH, 3);
    ctx.fillStyle = active ? "#23252a" : "#17181c"; ctx.fill();
    ctx.strokeStyle = active ? acc : "#2a2d33"; ctx.lineWidth = 1; ctx.stroke();
    // 2px muted studio color key along top edge
    ctx.fillStyle = col; ctx.fillRect(a + 2, secTop + 1, Math.max(0, sw - 2), 2);
    ctx.fillStyle = active ? "#f4f2ec" : "#c8cad0"; ctx.font = "600 11.5px -apple-system, sans-serif";
    ctx.save(); ctx.beginPath(); ctx.rect(a + 2, secTop, Math.max(0, sw - 4), secH); ctx.clip();
    ctx.fillText(x.name + (x.loop ? " ⟲" : ""), a + 8, secTop + 21);
    ctx.restore();
  });

  // Bar 1 marker
  const x1 = g.x(+s.offset_sec || 0);
  ctx.fillStyle = acc; ctx.fillRect(x1, waveTop - 4, 2, g.h - waveTop + 4);
  ctx.font = "700 9.5px ui-monospace, Menlo, monospace";
  ctx.fillText("BAR 1", x1 + 4, waveBot - 5);

  // Active Loop Range Bracket on OLED timeline
  if (loopSection && selSection != null && s.sections[selSection]) {
    const lx = s.sections[selSection];
    const la = g.x(barToAudioSec(s, lx.start_bar)), lb = g.x(barToAudioSec(s, lx.start_bar + lx.bars));
    ctx.fillStyle = "rgba(242, 171, 66, 0.08)";
    ctx.fillRect(la, waveTop, Math.max(2, lb - la), waveH);
    ctx.strokeStyle = acc; ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(la, waveTop + 6); ctx.lineTo(la, waveTop); ctx.lineTo(lb, waveTop); ctx.lineTo(lb, waveTop + 6);
    ctx.stroke();
  }

  // Hover crosshair HUD tooltip
  if (hoverInfo && hoverInfo.px >= 0 && hoverInfo.px <= g.w) {
    const hx = hoverInfo.px;
    ctx.strokeStyle = "rgba(238, 242, 248, 0.25)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, waveTop); ctx.lineTo(hx, g.h); ctx.stroke();
    const secObj = s.sections.find(x => hoverInfo.bar >= x.start_bar && hoverInfo.bar < x.start_bar + x.bars);
    const beatNow = barToBeat(s.meter, Math.max(0, hoverInfo.bar));
    let chNow = "";
    for (const ch of s.chords || []) if (ch.beat <= beatNow + 0.01) chNow = ch.chord;
    const tip = `${fmtBarBeat(s, hoverInfo.bar)} · ${fmtSec(hoverInfo.sec)}${secObj ? " · " + secObj.name : ""}${chNow && chNow !== "N.C." ? " · " + chNow : ""}`;
    ctx.font = "600 10.5px ui-monospace, Menlo, monospace";
    const tw = ctx.measureText(tip).width + 12;
    const tx = Math.min(g.w - tw - 4, Math.max(4, hx + 8));
    rrect(ctx, tx, waveTop + 4, tw, 18, 4);
    ctx.fillStyle = "rgba(8, 11, 16, 0.92)"; ctx.fill();
    ctx.strokeStyle = "rgba(255,255,255,0.16)"; ctx.lineWidth = 1; ctx.stroke();
    ctx.fillStyle = "#eef2f8"; ctx.fillText(tip, tx + 6, waveTop + 16);
  }

  // Playhead & live telemetry readout (with optional section loop)
  if (playing) {
    const pos = playPos();
    if (loopSection && selSection != null && s.sections[selSection]) {
      const sec = s.sections[selSection];
      const endSec = barToAudioSec(s, sec.start_bar + sec.bars);
      if (pos >= endSec - 0.015) { playFrom(sec.start_bar); return; }
    }
    const px = g.x(pos);
    ctx.save();
    ctx.shadowColor = acc2; ctx.shadowBlur = 8;
    ctx.fillStyle = acc2; ctx.fillRect(px, 0, 2, g.h);
    ctx.restore();
    if ($("#teleTime")) $("#teleTime").textContent = fmtSec(pos);
    if ($("#teleBar")) $("#teleBar").textContent = fmtBarBeat(s, audioSecToBar(s, pos));
    drawLiveMeter();
    drawLiveScope();
    requestAnimationFrame(draw);
  }
}

function editSection() {
  const s = state.song, box = $("#secEdit"); if (selSection == null) { box.innerHTML = ""; return; } const x = s.sections[selSection];
  box.innerHTML = `<div class="sec-inspector"><div class="row">
    <input id="sName" value="${esc(x.name)}" style="width:150px"> <label>Bar</label><input id="sStart" type="number" class="mono" value="${x.start_bar + 1}" style="width:66px">
    <label>Bars</label><input id="sBars" type="number" min="1" class="mono" value="${x.bars}" style="width:66px"> <input id="sCue" placeholder="Spoken cue (default: name)" value="${esc(x.cue_text || "")}" style="width:190px">
    <label class="flat-tog${x.cue !== false ? " on" : ""}" id="sCueLbl"><input type="checkbox" id="sCueOn" ${x.cue !== false ? "checked" : ""} hidden>Cue</label>
    <label class="flat-tog${x.loop ? " on" : ""}" id="sLoopLbl"><input type="checkbox" id="sLoop" ${x.loop ? "checked" : ""} hidden>Loop</label>
    <button id="sSplit">Split</button><button id="sMerge">Merge next</button><button id="sDel" class="danger">Delete</button></div>
    <div class="secbar">${["Intro","Verse","Pre-Chorus","Chorus","Bridge","Vamp","Tag","Interlude","Outro"].map(n => `<span class="chip" data-nm="${n}">${n}</span>`).join("")}</div></div>`;
  const upd = () => { scheduleSave(); draw(); };
  $("#sName").onchange = e => { x.name = e.target.value; upd(); };
  $$("[data-nm]").forEach(ch => ch.onclick = () => { const base = ch.dataset.nm; const same = s.sections.filter((y, j) => j !== selSection && y.name.startsWith(base)).length; x.name = same ? `${base} ${same + 1}` : base; $("#sName").value = x.name; upd(); });
  $("#sStart").onchange = e => { x.start_bar = Math.max(0, +e.target.value - 1); s.sections.sort((a, b) => a.start_bar - b.start_bar); upd(); };
  $("#sBars").onchange = e => { x.bars = Math.max(1, +e.target.value); upd(); };
  $("#sCue").onchange = e => { x.cue_text = e.target.value || undefined; upd(); };
  $("#sCueOn").onchange = e => { x.cue = e.target.checked; $("#sCueLbl").classList.toggle("on", x.cue); upd(); };
  $("#sLoop").onchange = e => { x.loop = e.target.checked; $("#sLoopLbl").classList.toggle("on", x.loop); upd(); };
  $("#sSplit").onclick = () => { if (x.bars < 2) return; const h = Math.floor(x.bars / 2); s.sections.splice(selSection + 1, 0, {...x, name: x.name + " b", start_bar: x.start_bar + h, bars: x.bars - h}); x.bars = h; upd(); editSection(); };
  $("#sMerge").onclick = () => { const nx = s.sections[selSection + 1]; if (!nx) return; x.bars = nx.start_bar + nx.bars - x.start_bar; s.sections.splice(selSection + 1, 1); upd(); editSection(); };
  $("#sDel").onclick = () => { const prev = s.sections[selSection - 1]; if (prev) prev.bars += x.bars; s.sections.splice(selSection, 1); selSection = null; upd(); editSection(); };
}

// ---------- Studio Preview Bus (Web Audio + HPF + MONO/DIM + Safety Limiter + Stereo Meter + FFT Scope) ----------
let actx = null, playing = false, sources = [], stemGainNodes = {}, clickGainNode = null;
let masterGainNode = null, hpfNode = null, monoNode = null;
let analyserL = null, analyserR = null, analyserFFT = null;
let meterBufL = null, meterBufR = null, fftBuf = null, fftPeak = null, peakHoldL = 0, peakHoldR = 0;
let playStartCtx = 0, playStartSec = 0, bufCache = {};

function updateMonitorBus() {
  if (masterGainNode) masterGainNode.gain.value = masterGainVal * (dimMode ? 0.25 : 1.0);
  if (hpfNode) {
    hpfNode.type = hpfHz >= 25 ? "highpass" : "allpass";
    hpfNode.frequency.value = Math.max(20, hpfHz || 20);
  }
  if (monoNode) {
    monoNode.channelCount = monoMode ? 1 : 2;
    monoNode.channelCountMode = monoMode ? "explicit" : "max";
  }
}

function drawIdleScope() {
  const cv = $("#specScope"); if (!cv) return;
  const ctx = cv.getContext("2d"), w = cv.width, h = cv.height;
  ctx.fillStyle = "#060708"; ctx.fillRect(0, 0, w, h);
  ctx.strokeStyle = "rgba(255,255,255,0.06)"; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
  ctx.fillStyle = "#484d56"; ctx.font = "8px ui-monospace, Menlo, monospace";
  ctx.fillText("RTA", 4, 10);
}

function drawLiveScope() {
  const cv = $("#specScope"); if (!cv || !analyserFFT || !fftBuf) return;
  analyserFFT.getByteFrequencyData(fftBuf);
  const ctx = cv.getContext("2d"), w = cv.width, h = cv.height;
  const acc = cssVar("--acc", "#d9a441"), acc2 = cssVar("--acc2", "#5fb3c9");
  ctx.fillStyle = "#060708"; ctx.fillRect(0, 0, w, h);
  const bars = 24, bw = (w - 4) / bars;
  if (!fftPeak || fftPeak.length !== bars) fftPeak = new Float32Array(bars);
  const grad = ctx.createLinearGradient(0, h, 0, 2);
  grad.addColorStop(0, acc2); grad.addColorStop(0.8, acc); grad.addColorStop(1, "#d9534f");
  for (let i = 0; i < bars; i++) {
    const lo = Math.floor(Math.pow(fftBuf.length, i / bars));
    const hi = Math.max(lo + 1, Math.floor(Math.pow(fftBuf.length, (i + 1) / bars)));
    let mx = 0;
    for (let k = lo; k < Math.min(hi, fftBuf.length); k++) if (fftBuf[k] > mx) mx = fftBuf[k];
    const v = mx / 255;
    fftPeak[i] = Math.max(v, fftPeak[i] * 0.92);
    const bh = Math.max(1, v * (h - 4));
    const x = 2 + i * bw;
    ctx.fillStyle = grad;
    ctx.fillRect(x, h - 2 - bh, Math.max(1.5, bw - 1.5), bh);
    ctx.fillStyle = "rgba(236,234,228,0.75)";
    ctx.fillRect(x, h - 2 - Math.max(1, fftPeak[i] * (h - 4)), Math.max(1.5, bw - 1.5), 1);
  }
}

async function loadBuf(url) { if (bufCache[url]) return bufCache[url]; const r = await fetch(url); const b = await actx.decodeAudioData(await r.arrayBuffer()); return bufCache[url] = b; }

function drawIdleMeter() {
  const cv = $("#levelMeter"); if (!cv) return;
  const ctx = cv.getContext("2d"), w = cv.width, h = cv.height;
  ctx.fillStyle = "#040508"; ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = "#161d29";
  ctx.fillRect(4, 5, w - 8, 7);
  ctx.fillRect(4, 16, w - 8, 7);
  if ($("#clipLed")) $("#clipLed").classList.remove("hot");
}

function drawLiveMeter() {
  const cv = $("#levelMeter"); if (!cv || !analyserL || !analyserR) return;
  analyserL.getFloatTimeDomainData(meterBufL);
  analyserR.getFloatTimeDomainData(meterBufR);
  let pkL = 0, pkR = 0, sumL = 0, sumR = 0;
  for (let i = 0; i < meterBufL.length; i++) {
    const a = Math.abs(meterBufL[i]), b = Math.abs(meterBufR[i]);
    if (a > pkL) pkL = a; if (b > pkR) pkR = b;
    sumL += a * a; sumR += b * b;
  }
  const rmsL = Math.sqrt(sumL / meterBufL.length), rmsR = Math.sqrt(sumR / meterBufR.length);
  peakHoldL = Math.max(pkL, peakHoldL * 0.94);
  peakHoldR = Math.max(pkR, peakHoldR * 0.94);
  const toX = v => Math.max(0, Math.min(1, (20 * Math.log10(Math.max(v, 1e-4)) + 48) / 48));
  const ctx = cv.getContext("2d"), w = cv.width, h = cv.height, bw = w - 8;
  ctx.fillStyle = "#040508"; ctx.fillRect(0, 0, w, h);
  const drawCh = (y, rms, pk, hold) => {
    ctx.fillStyle = "#141a24"; ctx.fillRect(4, y, bw, 7);
    const grad = ctx.createLinearGradient(4, 0, 4 + bw, 0);
    grad.addColorStop(0, "#38d9f5"); grad.addColorStop(0.68, "#4fc37f"); grad.addColorStop(0.86, "#f2ab42"); grad.addColorStop(1, "#ef5454");
    ctx.fillStyle = grad; ctx.globalAlpha = 0.45; ctx.fillRect(4, y, bw * toX(pk), 7);
    ctx.globalAlpha = 1; ctx.fillRect(4, y, bw * toX(rms), 7);
    ctx.fillStyle = "#eef2f8"; ctx.fillRect(4 + Math.max(0, bw * toX(hold) - 2), y, 2, 7);
  };
  drawCh(5, rmsL, pkL, peakHoldL);
  drawCh(16, rmsR, pkR, peakHoldR);
  if ($("#clipLed")) $("#clipLed").classList.toggle("hot", Math.max(pkL, pkR) >= 0.96);
}

async function playFrom(bar) {
  const s = state.song; if (!s.stems.length) return toast("No stems yet", true);
  actx = actx || new AudioContext();
  if (actx.state === "suspended") await actx.resume();
  stopPlayback(); $("#play").innerHTML = '<span class="spin"></span> Loading';

  // Master studio preview bus: stemBus -> HPF -> masterGain (with DIM) -> MONO sum -> limiter -> analysers -> out
  const stemBus = actx.createGain();
  hpfNode = actx.createBiquadFilter(); hpfNode.Q.value = 0.707;
  const master = masterGainNode = actx.createGain();
  monoNode = actx.createGain();
  const limiter = actx.createDynamicsCompressor();
  limiter.threshold.value = -1.5; limiter.knee.value = 3; limiter.ratio.value = 18;
  limiter.attack.value = 0.002; limiter.release.value = 0.08;
  const splitter = actx.createChannelSplitter(2);
  analyserL = actx.createAnalyser(); analyserR = actx.createAnalyser(); analyserFFT = actx.createAnalyser();
  analyserL.fftSize = 512; analyserR.fftSize = 512; analyserFFT.fftSize = 512; analyserFFT.smoothingTimeConstant = 0.78;
  meterBufL = new Float32Array(analyserL.fftSize); meterBufR = new Float32Array(analyserR.fftSize);
  fftBuf = new Uint8Array(analyserFFT.frequencyBinCount);
  peakHoldL = 0; peakHoldR = 0;
  stemBus.connect(hpfNode);
  hpfNode.connect(master);
  master.connect(monoNode);
  monoNode.connect(limiter);
  limiter.connect(actx.destination);
  limiter.connect(analyserFFT);
  limiter.connect(splitter);
  splitter.connect(analyserL, 0);
  splitter.connect(analyserR, 1);
  updateMonitorBus();

  // Load all non-Guide stems so live Solo/Mute works without restarting
  const playable = s.stems.map((st, idx) => ({st, idx})).filter(({st}) => st.group !== "Guide");
  const bufs = await Promise.all(playable.map(({st}) => loadBuf(`/api/songs/${s.id}/audio/${encodeURIComponent(st.file)}`)));
  const start = Math.max(0, barToAudioSec(s, bar)); const t0 = actx.currentTime + 0.1;
  stemGainNodes = {};
  playable.forEach(({idx}, k) => {
    const src = actx.createBufferSource(); src.buffer = bufs[k];
    const gn = actx.createGain();
    stemGainNodes[idx] = gn;
    src.connect(gn).connect(stemBus);
    src.start(t0, start);
    sources.push(src);
  });
  updateLiveStemGains();

  // Click bus (always loaded so live Click pill toggles instantaneously)
  delete bufCache[`/api/songs/${s.id}/render/click`];
  const cb = await loadBuf(`/api/songs/${s.id}/render/click`);
  const ci = s.count_in_bars ?? state.settings.count_in_bars;
  const ciSec = ci * qpb(...meterAt(s.meter, 0)) * 60 / s.tempo_map[0].bpm;
  const cstart = ciSec + (start - (+s.offset_sec || 0));
  const csrc = actx.createBufferSource(); csrc.buffer = cb;
  clickGainNode = actx.createGain();
  clickGainNode.gain.value = $("#withClick")?.checked ? clickGainVal : 0;
  csrc.connect(clickGainNode).connect(master);
  if (cstart >= 0) csrc.start(t0, cstart); else csrc.start(t0 - cstart, 0);
  sources.push(csrc);

  playing = true; playStartCtx = t0; playStartSec = start; $("#play").textContent = "■ Stop"; draw();
}
const playPos = () => playStartSec + (actx.currentTime - playStartCtx);
function stopPlayback() {
  sources.forEach(s => { try { s.stop(); } catch {} });
  sources = []; stemGainNodes = {}; clickGainNode = null; masterGainNode = null; hpfNode = null; monoNode = null; playing = false;
  const p = $("#play"); if (p) p.textContent = "▶ Play";
  drawIdleMeter();
  drawIdleScope();
}

// ---------- versions ----------
async function versionsPanel(kind, id, el) {
  const vs = await api(`/api/versions/${kind}/${id}`);
  el.innerHTML = vs.length ? `<table>${vs.slice(0, 30).map(v => `<tr><td class="mono" style="font-size:12px">${v.stamp.slice(0, 4)}-${v.stamp.slice(4, 6)}-${v.stamp.slice(6, 8)} ${v.stamp.slice(9, 11)}:${v.stamp.slice(11, 13)}:${v.stamp.slice(13, 15)}</td><td class="muted">${esc(v.label)}</td>
    <td><button data-diff="${v.stamp}">Diff</button> <button data-restore="${v.stamp}">Restore</button></td></tr>`).join("")}</table><div id="diffBox"></div>` : `<span class="muted">No earlier versions yet. Every save keeps one.</span>`;
  $$("[data-diff]", el).forEach(b => b.onclick = async () => { const t = await (await api(`/api/versions/${kind}/${id}/${b.dataset.diff}/diff`)).text();
    $("#diffBox", el).innerHTML = `<pre class="diff">${t.split("\n").map(l => `<span class="${l.startsWith("+") ? "a" : l.startsWith("-") ? "d" : ""}">${esc(l)}</span>`).join("\n") || "No changes"}</pre>`; });
  $$("[data-restore]", el).forEach(b => b.onclick = async () => { if (!confirm("Restore this version? The current one is kept as a version too.")) return; await api(`/api/versions/${kind}/${id}/${b.dataset.restore}/restore`, {method: "POST"}); toast("Restored"); route(); });
}

// ---------- setlist view ----------
function keyRootIdx(k) {
  if (!k) return -1;
  const base = k.replace(/m$/, "").replace("C#", "Db").replace("D#", "Eb").replace("F#", "Gb").replace("G#", "Ab").replace("A#", "Bb");
  return ["C","Db","D","Eb","E","F","Gb","G","Ab","A","Bb","B"].indexOf(base);
}
function keyTransition(k1, k2) {
  const a = keyRootIdx(k1), b = keyRootIdx(k2);
  if (a < 0 || b < 0) return "";
  if (k1 === k2) return `<span class="key-hop">Same key</span>`;
  let diff = (b - a + 12) % 12; if (diff > 6) diff -= 12;
  return `<span class="key-hop">${esc(k1)} → ${esc(k2)} (${diff >= 0 ? "+" : ""}${diff} st)</span>`;
}

async function setlistView(id) {
  const sl = state.setlist = await api("/api/setlists/" + id);
  const songs = await api("/api/songs"); const byId = Object.fromEntries(songs.map(s => [s.id, s]));
  const net = await api("/api/network");
  const saveSl = async () => { state.setlist = await api("/api/setlists/" + sl.id, {method: "PUT", json: sl}); refreshNav(); updateSlHealth(); };
  const updateSlHealth = () => {
    const el = $("#slHealth"); if (!el) return;
    const totalSec = sl.songs.reduce((acc, sid) => acc + (byId[sid]?.duration_sec || 0), 0);
    const h0 = state.settings.ltc_start_hour || 1;
    const h1 = state.settings.ltc_per_song ? (h0 + Math.max(0, sl.songs.length - 1)) % 24 : h0;
    const keys = sl.songs.map(sid => byId[sid]?.key).filter(Boolean);
    el.innerHTML = `<div class="lcd-cell"><span class="lcd-lbl">Songs</span><span class="lcd-val acc">${sl.songs.length}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Show Time</span><span class="lcd-val cyan">${fmtSec(totalSec)}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">LTC Span</span><span class="lcd-val">${String(h0).padStart(2,"0")}:00 – ${String(h1).padStart(2,"0")}:00</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Keys</span><span class="lcd-val">${esc(keys.join(" · ") || "--")}</span></div>`;
  };
  main.innerHTML = `<div class="studio-bar"><div class="studio-id"><input class="title-inline" id="slName" value="${esc(sl.name)}"><input class="artist-inline" id="slDate" placeholder="Date" value="${esc(sl.date || "")}"></div></div>
  <div class="transport-strip" id="slHealth"></div>
  <div class="workspace">
  <div class="card"><div class="card-head"><h3>Songs</h3><span class="card-sub">Drag rows or use ↑ / ↓ to reorder show flow</span></div><div id="order"></div>
    <div class="row" style="margin-top:10px"><select id="addS"><option value="">Add a song…</option>${songs.map(s => `<option value="${s.id}">${esc(s.title)}</option>`).join("")}</select></div></div>
  <div class="card"><div class="card-head"><h3>Export</h3><span class="card-sub">Ableton Live show set, PDF setlist, ChordPro, and vocal stems</span></div><div class="row"><button class="primary" id="expSet">Export set to Ableton</button><button id="pdf">Setlist PDF</button><button id="cho">ChordPro charts (zip)</button><button id="voxZip" title="Download all Vocals stems in setlist order (for LALAL.AI, etc.)">Export Vocals (zip)</button>
    <span class="muted mono" style="font-size:11.5px">Locators: ${esc(state.settings.locator_format)} · gap ${state.settings.gap_bars} bars · LTC ${state.settings.ltc_fps} fps</span></div><div id="expOut" style="margin-top:8px"></div></div>
  <div class="card"><h3>iPad charts</h3><div class="row" style="align-items:flex-start"><div style="width:150px;background:#fff;padding:6px;border-radius:4px">${net.qr_svg}</div>
    <div class="col"><span>Scan, or open <a href="${net.url}?set=${sl.id}" target="_blank">${esc(net.url)}?set=${sl.id}</a></span><span class="muted">Also at ${esc(net.bonjour)} on the same Wi-Fi.</span>
    <span class="muted">Charts follow Live once this set is exported and Live sends MIDI clock to "${esc(state.settings.midi_clock_port)}".</span></div></div></div>
  <div class="card"><h3>Planning Center</h3><div class="row"><input id="pcoId" placeholder="Application ID" value="${esc(state.settings.pco_app_id || "")}"><input id="pcoSec" type="password" placeholder="Secret (saved locally)"><button id="pcoGo">Find upcoming plans</button></div><div id="pcoPlans"></div>
    <div class="muted" style="font-size:11.5px;margin-top:6px">Make a personal access token at api.planningcenteronline.com/oauth/applications. Songs are matched to your library by title.</div></div>
  <div class="card"><h3>Notes</h3><textarea id="slNotes" rows="3" style="width:100%">${esc(sl.notes || "")}</textarea></div>
  <div class="card"><h3>Versions</h3><div id="versions"></div></div></div>`;
  $("#slName").onchange = e => { sl.name = e.target.value; saveSl(); };
  $("#slDate").onchange = e => { sl.date = e.target.value; saveSl(); };
  $("#slNotes").onchange = e => { sl.notes = e.target.value; saveSl(); };
  let dragIdx = null;
  const renderOrder = () => {
    $("#order").innerHTML = sl.songs.map((sid, i) => {
      const s = byId[sid] || {title: "(missing)"};
      const prev = i > 0 ? byId[sl.songs[i - 1]] : null;
      const hop = prev ? keyTransition(prev.key, s.key) : "";
      return `<div class="list-song" draggable="true" data-idx="${i}"><span class="n">${i + 1}</span><span class="t">${esc(s.title)}</span>${hop}<span class="muted mono" style="font-size:12px">${esc(s.key || "")} ${s.tempo_map ? bpmOf(s) : ""}</span>
      <button data-up="${i}">↑</button><button data-dn="${i}">↓</button><button data-go="#song/${sid}">Edit</button><button class="danger" data-rm="${i}">✕</button></div>`;
    }).join("") || `<span class="muted">Empty</span>`;
    $$("#order .list-song").forEach(row => {
      row.ondragstart = () => { dragIdx = +row.dataset.idx; };
      row.ondragover = e => { e.preventDefault(); row.classList.add("drag-over"); };
      row.ondragleave = () => row.classList.remove("drag-over");
      row.ondrop = e => {
        e.preventDefault(); row.classList.remove("drag-over");
        const to = +row.dataset.idx;
        if (dragIdx == null || dragIdx === to) return;
        const [moved] = sl.songs.splice(dragIdx, 1);
        sl.songs.splice(to, 0, moved);
        dragIdx = null; renderOrder(); saveSl();
      };
    });
    $$("[data-up]").forEach(b => b.onclick = () => { const i = +b.dataset.up; if (i > 0) { [sl.songs[i - 1], sl.songs[i]] = [sl.songs[i], sl.songs[i - 1]]; renderOrder(); saveSl(); } });
    $$("[data-dn]").forEach(b => b.onclick = () => { const i = +b.dataset.dn; if (i < sl.songs.length - 1) { [sl.songs[i + 1], sl.songs[i]] = [sl.songs[i], sl.songs[i + 1]]; renderOrder(); saveSl(); } });
    $$("[data-rm]").forEach(b => b.onclick = () => { sl.songs.splice(+b.dataset.rm, 1); renderOrder(); saveSl(); });
    updateSlHealth();
  };
  renderOrder();
  $("#addS").onchange = e => { if (e.target.value) { sl.songs.push(e.target.value); renderOrder(); saveSl(); } e.target.value = ""; };
  $("#expSet").onclick = e => busy(e.target, async () => { const r = await api(`/api/setlists/${sl.id}/export`, {method: "POST"}); showExport(r.path, "#expOut"); toast("Set exported"); });
  $("#pdf").onclick = () => download(`/api/setlists/${sl.id}/pdf`);
  $("#cho").onclick = () => download(`/api/setlists/${sl.id}/chordpro.zip`);
  $("#voxZip").onclick = () => download(`/api/setlists/${sl.id}/vocals.zip`);
  $("#pcoGo").onclick = e => busy(e.target, async () => {
    const plans = await api("/api/pco/plans", {json: {app_id: $("#pcoId").value, secret: $("#pcoSec").value}});
    $("#pcoPlans").innerHTML = plans.map((p, i) => `<div class="list-song"><span class="t">${esc(p.service_type)}: ${esc(p.title || "")} <span class="muted">${esc(p.dates)}</span></span><button data-plan="${i}">Make setlist</button></div>`).join("") || "No upcoming plans";
    $$("[data-plan]").forEach(b => b.onclick = () => busy(b, async () => { const p = plans[+b.dataset.plan];
      const n = await api("/api/pco/import", {json: {...p, name: `${p.service_type} ${p.dates}`, date: p.dates}}); await refreshNav(); location.hash = "#setlist/" + n.id; }));
  });
  versionsPanel("setlist", sl.id, $("#versions"));
}

// ---------- tools ----------
async function toolsView() {
  const voices = await api("/api/tools/voices");
  main.innerHTML = `<div class="page-pad"><h2>Tools</h2>
  <div class="card"><h3>LTC timecode file</h3><div class="row"><input id="lStart" class="mono" value="01:00:00:00" style="width:124px"><select id="lFps"><option>24</option><option>25</option><option value="29.97df">29.97 drop</option><option selected>30</option></select>
    <input id="lLen" type="number" class="mono" value="300" style="width:90px"> seconds <button id="lGo" class="primary">Make LTC .wav</button></div></div>
  <div class="card"><h3>Spoken cue (Broadcast DSP chain)</h3><div class="row"><input id="cText" placeholder="Chorus" style="width:220px"><select id="cVoice">${voices.map(v => `<option ${v === state.settings.cue_voice ? "selected" : ""}>${esc(v)}</option>`).join("")}</select><button id="cGo" class="primary">Make cue .wav</button></div></div>
  <div class="card"><h3>Check an LTC file</h3><div class="row"><input type="file" id="chk" accept=".wav,.aif,.aiff"><select id="chkFps"><option>24</option><option>25</option><option value="29.97df">29.97 drop</option><option selected>30</option></select><button id="chkGo">Check</button></div><div id="chkOut" class="note"></div></div></div>`;
  $("#lGo").onclick = () => download("/api/tools/ltc", {start: $("#lStart").value, fps: $("#lFps").value === "29.97df" ? "29.97df" : +$("#lFps").value, seconds: +$("#lLen").value});
  $("#cGo").onclick = () => $("#cText").value && download("/api/tools/cue", {text: $("#cText").value, voice: $("#cVoice").value});
  $("#chkGo").onclick = e => busy(e.target, async () => { const fd = new FormData(); fd.append("files", $("#chk").files[0]);
    const r = await api(`/api/tools/ltc-check?fps=${encodeURIComponent($("#chkFps").value)}`, {method: "POST", body: fd});
    $("#chkOut").textContent = r.ok ? `Channel ${r.channel}: ${r.first} to ${r.last}, ${r.frames} frames, ${r.discontinuities} jumps` : r.message; });
}

async function monitorView() {
  main.innerHTML = `<div class="page-pad"><h2>MIDI &amp; Timecode Monitor</h2>
  <div class="transport-strip" style="border:1px solid var(--line);border-radius:6px;margin-bottom:12px" id="mon"></div>
  <div class="card"><h3>Incoming MIDI (clock hidden)</h3><pre class="diff" id="midiLog"></pre></div>
  <div class="card"><h3>Ports</h3><pre class="diff" id="ports"></pre></div></div>`;
  const ports = await api("/api/midi/ports"); $("#ports").textContent = JSON.stringify(ports, null, 1);
  const tick = async () => { if (location.hash !== "#monitor") return; const m = await api("/api/monitor");
    $("#mon").innerHTML = `<div class="lcd-cell"><span class="lcd-lbl">Transport</span><span class="lcd-val ${m.playing ? "cyan" : ""}">${m.playing ? "PLAYING" : "STOPPED"}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Clock BPM</span><span class="lcd-val acc">${m.bpm ? m.bpm.toFixed(2) : "--"}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Beat</span><span class="lcd-val">${m.beat.toFixed(2)}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Timecode Out</span><span class="lcd-val">${m.timecode ? m.timecode.map(x => String(x).padStart(2, "0")).join(":") : "--:--:--:--"}</span></div><div class="t-sep"></div>
      <div class="lcd-cell"><span class="lcd-lbl">Status</span><span class="muted mono" style="font-size:11.5px">${esc(m.ports || "")}</span></div>`;
    $("#midiLog").textContent = m.midi.slice(-40).reverse().map(x => new Date(x.t * 1000).toLocaleTimeString() + "  " + x.hex).join("\n"); setTimeout(tick, 250); };
  tick();
}

async function chartsInfoView() {
  const net = await api("/api/network");
  main.innerHTML = `<div class="page-pad"><h2>iPad charts</h2><div class="card"><div class="row" style="align-items:flex-start"><div style="width:180px;background:#fff;padding:6px;border-radius:4px">${net.qr_svg}</div>
  <div class="col"><span>Open <a href="${net.url}" target="_blank">${esc(net.url)}</a> on each iPad (same Wi-Fi), or scan the code.</span><span class="muted">Bonjour name: ${esc(net.bonjour)}</span>
  <span class="muted">In Live: Settings > Link, Tempo &amp; MIDI > set "${esc(state.settings.midi_clock_port)}" Output Sync on. Turn on the IAC Driver in Audio MIDI Setup first.</span></div></div></div></div>`;
}

// ---------- settings ----------
async function settingsView() {
  const st = state.settings = await api("/api/settings"); const ports = await api("/api/midi/ports");
  const outOpt = v => ["Master", "Ext 1/2", "Ext 3/4", "Ext 5/6", "Ext 7/8", "Ext 9/10", "Ext 11/12", "Ext 1", "Ext 2", "Ext 3", "Ext 4", "Ext 5", "Ext 6", "Ext 7", "Ext 8"].map(o => `<option ${o === v ? "selected" : ""}>${o}</option>`).join("");
  main.innerHTML = `<div class="page-pad"><h2>Settings</h2>
  <div class="card"><h3>Studio Look</h3><div class="grid2">
    <div class="col"><label>Theme Palette</label><select id="ui_look">
      <option value="obsidian">Obsidian (Flagship)</option><option value="sanctuary">Sanctuary (Walnut &amp; Brass)</option>
      <option value="midnight">Midnight</option><option value="warm">Warm Studio</option>
      <option value="mono">Mono Silver (Brushed Titanium)</option><option value="graphite">Graphite</option>
    </select></div>
    <div class="col"><label>Unified Accent</label><select id="ui_unified"><option value="false">Off (2-Tone Amber + Cyan)</option><option value="true">On (Single Accent)</option></select></div>
  </div></div>
  <div class="card"><h3>Export</h3><div class="grid2">
    <div class="col"><label>Locators for</label><select id="locator_format"><option value="setlist">Setlist (one locator per song)</option><option value="ableset">AbleSet</option><option value="plain">Plain (song and section locators)</option></select></div>
    <div class="col"><label>Gap between songs (bars)</label><input id="gap_bars" type="number" class="mono"></div>
    <div class="col"><label>Default count-in bars</label><input id="count_in_bars" type="number" class="mono"></div>
    <div class="col"><label>Warp mode for stems</label><select id="warp_mode"><option value="repitch">Re-Pitch (untouched at song tempo)</option><option value="complex">Complex</option><option value="complexpro">Complex Pro</option><option value="beats">Beats</option></select></div>
    <div class="col"><label>Sample rate</label><select id="sample_rate" class="mono"><option>44100</option><option>48000</option><option>96000</option></select></div>
    <div class="col"><label>STOP locator after songs (AbleSet)</label><select id="ableset_stop"><option value="true">Yes</option><option value="false">No</option></select></div>
    <div class="col"><label>PLAYNEXT after songs (Setlist)</label><select id="setlist_playnext"><option value="false">No</option><option value="true">Yes</option></select></div>
  </div></div>
  <div class="card"><h3>Click &amp; Cues (Studio DSP)</h3><div class="grid2">
    <div class="col"><label>Click sound</label><div class="row" style="gap:6px"><select id="click_sound" style="flex:1"><option value="wood">Woodblock (Modal)</option><option value="beep">Studio Beep</option><option value="clave">Clave</option><option value="rim">Rimshot</option></select><button type="button" id="testClick" title="Audition 1 bar of the selected studio click">▶ Test</button></div></div>
    <div class="col"><label>Tempo mode for drifting songs</label><select id="tempo_mode"><option value="whole">Whole BPM (stems warped to a steady click)</option><option value="follow">Follow the drummer (click follows)</option><option value="fixed">Fixed (no beat map)</option></select></div>
    <div class="col"><label>Click pitch (-6 to +6 st)</label><input id="click_pitch" type="number" min="-6" max="6" step="1" class="mono"></div>
    <div class="col"><label>Cue voice</label><input id="cue_voice"></div>
    <div class="col"><label>Cue lead (beats before section)</label><input id="cue_lead_beats" type="number" class="mono"></div>
  </div></div>
  <div class="card"><h3>Timecode</h3><div class="grid2">
    <div class="col"><label>LTC frame rate</label><select id="ltc_fps" class="mono"><option value="24">24</option><option value="25">25</option><option value="29.97df">29.97 drop</option><option value="30">30</option></select></div>
    <div class="col"><label>First song hour</label><input id="ltc_start_hour" type="number" class="mono"></div>
    <div class="col"><label>New hour for each song</label><select id="ltc_per_song"><option value="true">Yes</option><option value="false">No</option></select></div>
    <div class="col"><label>Clock from Live on</label><select id="midi_clock_port">${[st.midi_clock_port, ...ports.inputs].filter((v, i, a) => v && a.indexOf(v) === i).map(p => `<option>${esc(p)}</option>`).join("")}</select></div>
    <div class="col"><label>Send MTC to</label><select id="mtc_out_port"><option value="">Off</option>${ports.outputs.map(p => `<option ${p === st.mtc_out_port ? "selected" : ""}>${esc(p)}</option>`).join("")}</select></div>
  </div><div class="muted" style="margin-top:8px">MIDI port changes apply after restarting StageBuilder.</div></div>
  <div class="card"><h3>Outputs</h3><table>${["CLICK", "CUES", "LTC", "Stems"].map(k => `<tr><td>${k}</td><td><select data-out="${k}">${outOpt(st.outputs[k])}</select></td></tr>`).join("")}
    ${st.groups.map(g => `<tr><td>${esc(g.name)} stems</td><td><select data-out="${esc(g.name)}">${outOpt(st.outputs[g.name] || "")}<option value="" ${!st.outputs[g.name] ? "selected" : ""}>Same as Stems</option></select></td></tr>`).join("")}</table>
    <div class="muted" style="margin-top:8px">For full control, save a Live set with tracks named CLICK, CUES, LTC and your group names routed the way you want, and put it in the templates folder as user_template.als.</div></div>
  <div class="card"><h3>Stem groups &amp; keywords</h3><table id="groups"></table><button id="addGroup" style="margin-top:8px">Add group</button></div>
  <button class="primary" id="saveSt">Save settings</button></div>`;
  $("#ui_look").value = getLook();
  $("#ui_unified").value = String(getUnified());
  $("#ui_look").onchange = e => applyLook(e.target.value, true);
  $("#ui_unified").onchange = e => applyUnified(e.target.value === "true", true);
  $("#testClick").onclick = () => {
    const p = +($("#click_pitch")?.value || 0);
    const a = new Audio(`/api/tools/click-preview?sound=${encodeURIComponent($("#click_sound").value)}&bpm=120&pitch=${p}&t=${Date.now()}`);
    a.play().catch(() => {});
  };
  for (const k of ["tempo_mode", "locator_format", "gap_bars", "count_in_bars", "warp_mode", "sample_rate", "click_sound", "click_pitch", "cue_voice", "cue_lead_beats", "ltc_fps", "ltc_start_hour", "midi_clock_port", "mtc_out_port"]) if ($("#" + k)) $("#" + k).value = st[k] ?? "";
  for (const k of ["ableset_stop", "ltc_per_song", "setlist_playnext"]) $("#" + k).value = String(st[k] ?? (k === "setlist_playnext" ? false : true));
  const rg = () => { $("#groups").innerHTML = `<tr><th>Group</th><th>Keywords (comma separated)</th><th>Color (0-69)</th><th></th></tr>` + st.groups.map((g, i) => `<tr><td><input data-g="${i}" data-k="name" value="${esc(g.name)}"></td><td><input data-g="${i}" data-k="keywords" value="${esc(g.keywords.join(", "))}"></td><td><input data-g="${i}" data-k="color" type="number" class="mono" value="${g.color}"></td><td><button class="danger" data-gr="${i}">✕</button></td></tr>`).join("");
    $$("[data-g]").forEach(el => el.onchange = () => { const g = st.groups[+el.dataset.g]; g[el.dataset.k] = el.dataset.k === "keywords" ? el.value.split(",").map(x => x.trim()).filter(Boolean) : el.dataset.k === "color" ? +el.value : el.value; });
    $$("[data-gr]").forEach(b => b.onclick = () => { st.groups.splice(+b.dataset.gr, 1); rg(); }); };
  rg(); $("#addGroup").onclick = () => { st.groups.push({name: "New", color: 30, keywords: []}); rg(); };
  $("#saveSt").onclick = e => busy(e.target, async () => {
    st.ui_look = $("#ui_look").value;
    st.ui_unified = $("#ui_unified").value === "true";
    for (const k of ["tempo_mode", "locator_format", "warp_mode", "click_sound", "cue_voice", "midi_clock_port", "mtc_out_port"]) st[k] = $("#" + k).value;
    for (const k of ["gap_bars", "count_in_bars", "sample_rate", "click_pitch", "cue_lead_beats", "ltc_start_hour"]) st[k] = +$("#" + k).value;
    st.ltc_fps = $("#ltc_fps").value === "29.97df" ? "29.97df" : +$("#ltc_fps").value;
    for (const k of ["ableset_stop", "ltc_per_song", "setlist_playnext"]) st[k] = $("#" + k).value === "true";
    $$("[data-out]").forEach(el => { if (el.value) st.outputs[el.dataset.out] = el.value; else delete st.outputs[el.dataset.out]; });
    state.settings = await api("/api/settings", {method: "PUT", json: st}); toast("Settings saved");
  });
}

// ---------- Keyboard Shortcuts (Studio Transport) ----------
document.addEventListener("keydown", e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select" || e.target.isContentEditable) return;
  const s = state.song;
  if (!s || !location.hash.startsWith("#song/")) return;
  if (e.code === "Space") {
    e.preventDefault();
    playing ? stopPlayback() : playFrom(selSection != null ? s.sections[selSection].start_bar : 0);
  } else if (e.key === "c" || e.key === "C") {
    const cb = $("#withClick"); if (cb) { cb.checked = !cb.checked; cb.dispatchEvent(new Event("change")); }
  } else if (e.key === "l" || e.key === "L") {
    $("#loopBtn")?.click();
  } else if (e.key === "[" && s.sections.length) {
    selSection = selSection == null ? 0 : Math.max(0, selSection - 1); draw(); editSection();
  } else if (e.key === "]" && s.sections.length) {
    selSection = selSection == null ? 0 : Math.min(s.sections.length - 1, selSection + 1); draw(); editSection();
  }
});

refreshNav().then(route);
