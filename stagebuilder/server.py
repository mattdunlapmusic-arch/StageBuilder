"""StageBuilder local web app. Run: python -m stagebuilder.server  (or ./StageBuilder.command on the Mac)."""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response

from . import als, analysis, extras, render
from .store import Library
from .sync import Engine

STATIC = Path(__file__).parent / "static"
PORT = int(os.environ.get("SB_PORT", "8765"))

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_app):
    import threading
    loop_ref["loop"] = asyncio.get_running_loop()
    loop_ref["midi"] = engine.open_ports()
    # Bonjour probing takes a few seconds; keep it off the startup path
    threading.Thread(target=lambda: loop_ref.__setitem__("zc", _advertise()), daemon=True).start()
    yield
    zc = loop_ref.get("zc")
    if zc and not isinstance(zc, str):
        zc.close()
    engine.close()


lib = Library()
engine = Engine(lib.settings())
app = FastAPI(title="StageBuilder", lifespan=lifespan)

# The server listens on the network so iPads can open the charts. Anyone else on that Wi-Fi
# (a church or venue network) must not be able to edit songs, open files or delete things.
REMOTE_OK = ("/charts", "/static/charts.html", "/api/charts/", "/ws", "/favicon.ico")
REMOTE_OK_EXACT = {("GET", "/api/setlists"), ("POST", "/api/sync/manual"), ("GET", "/api/sync/state")}


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost") and os.environ.get("SB_ALLOW_REMOTE") != "1":
        path = request.url.path
        if not (path.startswith(REMOTE_OK) or (request.method, path) in REMOTE_OK_EXACT):
            return JSONResponse({"detail": "Only the iPad charts are available from other devices."}, status_code=403)
    return await call_next(request)
sockets: set[WebSocket] = set()
loop_ref: dict = {}


def _push_state(state: dict):
    lp = loop_ref.get("loop")
    if not lp:
        return
    msg = json.dumps(state, default=float)
    for ws in list(sockets):
        asyncio.run_coroutine_threadsafe(_safe_send(ws, msg), lp)


async def _safe_send(ws, msg):
    try:
        await ws.send_text(msg)
    except Exception:
        sockets.discard(ws)


engine.state_listeners.append(_push_state)


def _advertise():
    try:
        from zeroconf import ServiceInfo, Zeroconf
        ip = local_ip()
        zc = Zeroconf()
        info = ServiceInfo("_http._tcp.local.", "StageBuilder._http._tcp.local.", addresses=[socket.inet_aton(ip)],
                           port=PORT, properties={"path": "/charts"}, server="stagebuilder.local.")
        zc.register_service(info)
        return zc
    except Exception as e:
        return str(e)


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ------------------------------------------------------------------ pages
@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text()


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@app.get("/charts", response_class=HTMLResponse)
def charts_page():
    return (STATIC / "charts.html").read_text()


@app.get("/static/{name}")
def static(name: str):
    p = (STATIC / name).resolve()
    if STATIC.resolve() not in p.parents or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


# ------------------------------------------------------------------ songs
@app.get("/api/songs")
def songs():
    return lib.list_songs()


@app.post("/api/songs")
async def new_song(req: Request):
    body = await req.json()
    return lib.new_song(body.get("title") or "Untitled", body.get("artist", ""))


@app.get("/api/songs/{sid}")
def get_song(sid: str):
    try:
        return lib.song(sid)
    except KeyError:
        raise HTTPException(404)


@app.put("/api/songs/{sid}")
async def put_song(sid: str, req: Request):
    body = await req.json()
    cur = lib.song(sid)
    body["id"] = sid
    body["stems"] = body.get("stems", cur["stems"])
    return lib.save_song(body)


@app.delete("/api/songs/{sid}")
def del_song(sid: str):
    lib.delete_song(sid)
    return {"ok": True}


def _ingest(sid: str, paths: list[Path]) -> list[dict]:
    added = []
    for p in paths:
        if p.suffix.lower() in extras.AUDIO_EXT:
            added.append(lib.add_stem(sid, p))
    song = lib.song(sid)
    if not song.get("duration_sec"):
        import soundfile as sf
        song["duration_sec"] = max(sf.info(str(lib.song_dir(sid) / "stems" / s["file"])).duration for s in song["stems"]) if song["stems"] else 0
        lib.save_song(song)
    return added


def _unzip_audio(zpath: Path, dest: Path) -> tuple[list[Path], list[Path]]:
    audio, sets = [], []
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            p = Path(info.filename)
            if info.is_dir() or "__MACOSX" in p.parts or p.name.startswith("._"):
                continue
            target = dest / p
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as s, open(target, "wb") as d:
                shutil.copyfileobj(s, d)
            if p.suffix.lower() in extras.AUDIO_EXT:
                audio.append(target)
            elif p.suffix.lower() == ".als" and "Backup" not in p.parts:
                sets.append(target)
    return audio, sets


@app.post("/api/songs/{sid}/stems")
async def upload_stems(sid: str, files: list[UploadFile] = File(...)):
    tmp = Path(tempfile.mkdtemp(prefix="sb-up-"))
    try:
        paths = []
        for f in files:
            p = tmp / Path(f.filename).name
            with open(p, "wb") as d:
                shutil.copyfileobj(f.file, d)
            if p.suffix.lower() == ".zip":
                audio, sets = _unzip_audio(p, tmp / p.stem)
                if sets:  # a Live project, not a folder of stems
                    info = als.read_set(sets[0])
                    if any(t["name"] == "SONG" for t in info["tracks"]):
                        return {"updated": als.update_from_set(lib, sets[0]), "added": []}
                    return {"created": als.import_project(lib, sets[0]), "added": []}
                paths += audio
            else:
                paths.append(p)
        return {"added": _ingest(sid, sorted(paths))}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/songs/{sid}/stems/link")
async def stems_from_link(sid: str, req: Request):
    body = await req.json()
    tmp = Path(tempfile.mkdtemp(prefix="sb-link-"))
    try:
        paths = await asyncio.to_thread(extras.fetch_stems, body["url"], tmp)
        if not paths:
            raise HTTPException(400, "No audio files found at that link.")
        return {"added": _ingest(sid, paths)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/songs/{sid}/stems/{idx}/reference")
def set_reference(sid: str, idx: int):
    """Mark a stem as the stereo reference mix: it moves to the muted REF track instead of the stems."""
    song = lib.song(sid)
    st = song["stems"].pop(idx)
    song["reference"] = "stems/" + st["file"]
    lib.save_song(song)
    return song


@app.post("/api/songs/{sid}/analyze")
async def analyze_song(sid: str, req: Request):
    body = await req.json() if (await req.body()) else {}
    want = tuple(body.get("want") or ("tempo", "key", "sections", "chords"))
    song = lib.song(sid)
    if not song["stems"]:
        raise HTTPException(400, "Add stems first.")
    mode = _tempo_mode_setting()
    r = await asyncio.to_thread(analysis.analyze, song["stems"], lib.song_dir(sid) / "stems", want, mode)
    lib.snapshot("song", sid, json.dumps(song, indent=2, sort_keys=True), "before analysis")
    for k in ("tempo_map", "meter", "offset_sec", "duration_sec", "tempo_jitter_ms", "tempo_lock_pct"):
        if k in r:
            song[k] = r[k]
    for k in ("key", "sections", "chords"):
        if k in r:
            song[k] = r[k]
    if "tempo" in want:
        song["tempo_follow"] = r.get("tempo_follow") or {"mode": "steady" if mode != "fixed" else "fixed"}
        if r.get("warp_tempo_map"):
            song["warp_tempo_map"] = r["warp_tempo_map"]
        else:
            song.pop("warp_tempo_map", None)
    song["analysis_notes"] = r["notes"]
    song["loudness"] = await asyncio.to_thread(analysis.stem_loudness, song["stems"], lib.song_dir(sid) / "stems")
    lib.save_song(song)
    return song


def _tempo_mode_setting() -> str:
    st = lib.settings()
    m = st.get("tempo_mode")
    if m in ("whole", "follow", "fixed"):
        return m
    return "follow" if st.get("dynamic_click") else "whole"


def _apply_tempo_mode(song: dict, mode: str) -> dict:
    """whole: one whole-number BPM, stems warped onto it from the beat map.
    follow: tempo automation = the beat map (stems untouched, click follows the drummer).
    fixed: one tempo (the current typical tempo), beat map dropped."""
    lib.snapshot("song", song["id"], json.dumps(song, indent=2, sort_keys=True), f"before tempo mode {mode}")
    if mode in ("whole", "follow"):
        bm = song.get("warp_tempo_map")
        if not bm:
            r = analysis.retrack_song(song, lib.song_dir(song["id"]) / "stems")
            if r:
                bm = r["tempo_map"]
                song["warp_tempo_map"], song["offset_sec"] = bm, r["offset_sec"]
                song["tempo_follow"] = {k: v for k, v in r.items() if k not in ("tempo_map", "offset_sec")}
        if bm:
            song["tempo_map"] = analysis.tempo_map_for_mode(bm, mode)
            song.setdefault("tempo_follow", {})["mode"] = mode
        else:
            song["tempo_follow"] = {"mode": "steady"}  # steady groove: one tempo already fits
    else:
        bpms = sorted(float(t["bpm"]) for t in song.get("tempo_map") or [{"bpm": 120}])
        song["tempo_map"] = [{"bar": 0, "bpm": round(bpms[len(bpms) // 2], 2)}]
        song.pop("warp_tempo_map", None)
        song["tempo_follow"] = {"mode": "fixed"}
    lib.save_song(song)
    return lib.song(song["id"])


def _ensure_tempo_mode(song_ids: list[str]):
    """Before export: songs never checked for drift (older imports) get the default tempo mode.
    Songs with a mode already chosen (tempo_follow present) are left alone."""
    mode = _tempo_mode_setting()
    if mode == "fixed":
        return
    for sid in song_ids:
        s = lib.song(sid)
        if s.get("stems") and "tempo_follow" not in s and len(s.get("tempo_map") or []) <= 1:
            _apply_tempo_mode(s, mode)


@app.post("/api/songs/{sid}/tempo-mode")
async def tempo_mode(sid: str, req: Request):
    body = await req.json() if (await req.body()) else {}
    mode = body.get("mode", "whole")
    if mode not in ("whole", "follow", "fixed"):
        raise HTTPException(400, "mode must be whole, follow or fixed")
    song = lib.song(sid)
    if not song.get("stems"):
        raise HTTPException(400, "Add stems first.")
    return await asyncio.to_thread(_apply_tempo_mode, song, mode)


@app.get("/api/songs/{sid}/loudness")
async def song_loudness(sid: str, refresh: int = 0):
    song = lib.song(sid)
    if song.get("loudness") and not refresh:
        return song["loudness"]
    ld = await asyncio.to_thread(analysis.stem_loudness, song["stems"], lib.song_dir(sid) / "stems")
    song["loudness"] = ld
    lib.save_song(song)
    return ld


@app.post("/api/songs/{sid}/snap-bar1")
async def snap_bar1(sid: str, req: Request):
    body = await req.json() if (await req.body()) else {}
    song = lib.song(sid)
    approx = float(body.get("offset_sec", song.get("offset_sec", 0.0)))
    window = float(body.get("window_sec", 0.15))
    res = await asyncio.to_thread(analysis.snap_bar1_transient, song["stems"], lib.song_dir(sid) / "stems", approx, window)
    if res["snapped"]:
        song["offset_sec"] = res["offset_sec"]
        lib.save_song(song)
    return res


@app.get("/api/tools/click-preview")
def click_preview(sound: str = "wood", bpm: float = 120.0, pitch: float = 0.0):
    """Render a 1-bar studio click audition WAV (accent + 3 beats) for instant preview."""
    import io, numpy as np, soundfile as sf
    from . import dsp
    sr = int(lib.settings().get("sample_rate", 48000))
    bpm = max(40.0, min(240.0, float(bpm)))
    period = 60.0 / bpm
    total = int(np.ceil((period * 4 + 0.15) * sr))
    buf = np.zeros(total, dtype=np.float32)
    acc = dsp.synth_click(sr, True, sound, pitch_st=pitch)
    norm = dsp.synth_click(sr, False, sound, pitch_st=pitch)
    for k in range(4):
        dsp.place_click(buf, k * period * sr, acc if k == 0 else norm)
    buf = dsp.limit_true_peak(buf, sr, -1.0)
    bio = io.BytesIO()
    sf.write(bio, buf, sr, format="WAV", subtype="PCM_16")
    return Response(bio.getvalue(), media_type="audio/wav")


@app.get("/api/songs/{sid}/peaks")
def peaks(sid: str, stem: int = -1, points: int = 1600, detail: int = 0):
    song = lib.song(sid)
    d = lib.song_dir(sid) / "stems"
    import hashlib
    key = hashlib.sha1(json.dumps([stem, points, detail, [x["file"] for x in song["stems"]]]).encode()).hexdigest()[:12]
    cache = lib.song_dir(sid) / "renders" / f"peaks-{key}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    import numpy as np
    if detail:
        if stem >= 0:
            pk = analysis.waveform_envelope(d / song["stems"][stem]["file"], points)
        else:
            envs = [analysis.waveform_envelope(d / s["file"], points) for s in song["stems"]]
            n = max((len(e["peak"]) for e in envs), default=0)
            if envs and n:
                p_arr = np.max([np.pad(np.array(e["peak"]), (0, n - len(e["peak"]))) for e in envs], axis=0)
                r_arr = np.sqrt(np.mean([np.pad(np.array(e["rms"]), (0, n - len(e["rms"]))) ** 2 for e in envs], axis=0))
                pk = {"peak": p_arr.round(3).tolist(), "rms": r_arr.round(3).tolist()}
            else:
                pk = {"peak": [], "rms": []}
    elif stem >= 0:
        pk = analysis.waveform_peaks(d / song["stems"][stem]["file"], points)
    else:
        arrs = [np.array(analysis.waveform_peaks(d / s["file"], points)) for s in song["stems"]]
        n = max((len(a) for a in arrs), default=0)
        pk = (np.max([np.pad(a, (0, n - len(a))) for a in arrs], axis=0).round(3).tolist() if arrs else [])
    cache.parent.mkdir(exist_ok=True)
    cache.write_text(json.dumps(pk))
    return pk


@app.get("/api/songs/{sid}/audio/{name}")
def audio(sid: str, name: str):
    p = (lib.song_dir(sid) / "stems" / name).resolve()
    if (lib.song_dir(sid) / "stems").resolve() not in p.parents or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/songs/{sid}/render/{role}")
def render_preview(sid: str, role: str):
    song = lib.song(sid)
    if role.upper() not in ("CLICK", "CUES", "LTC"):
        raise HTTPException(404)
    files = render.render_all(song, lib.settings(), lib.song_dir(sid) / "renders", roles=(role.upper(),))
    return FileResponse(files[role.upper()], media_type="audio/wav")


@app.post("/api/songs/{sid}/lyrics")
async def lyrics(sid: str, req: Request):
    body = await req.json()
    song = lib.song(sid)
    song["lyrics_text"] = body.get("text", "")
    song["lyrics"] = extras.place_lyrics(song, song["lyrics_text"])
    lib.save_song(song)
    return song


@app.get("/api/songs/{sid}/chordpro")
def chordpro(sid: str):
    s = lib.song(sid)
    return Response(extras.chordpro(s), media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{s["title"]}.cho"'})


@app.get("/api/songs/{sid}/lyrics.lrc")
def lrc(sid: str):
    s = lib.song(sid)
    return Response(extras.lyrics_lrc(s), media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{s["title"]}.lrc"'})


@app.get("/api/songs/{sid}/lyrics.json")
def lyrics_json(sid: str):
    s = lib.song(sid)
    return JSONResponse(extras.lyrics_json(s), headers={"Content-Disposition": f'attachment; filename="{s["title"]}.lyrics.json"'})


@app.post("/api/songs/{sid}/export")
def export_song(sid: str):
    _ensure_tempo_mode([sid])
    s = lib.song(sid)
    p = als.export(lib, [sid], lib.root / "exports", als._safe(s["title"]), lib.settings())
    return {"path": str(p)}


# ------------------------------------------------------------------ Ableton imports
@app.post("/api/import/ableton")
async def import_ableton(files: list[UploadFile] = File(...), song_id: str | None = None):
    """A zipped Live project (Collect All and Save) becomes a song. A bare .als exported by
    StageBuilder updates the songs in it (sections, tempo, muted clips); stem audio is never replaced."""
    tmp = Path(tempfile.mkdtemp(prefix="sb-als-"))
    try:
        f = files[0]
        p = tmp / Path(f.filename).name
        with open(p, "wb") as d:
            shutil.copyfileobj(f.file, d)
        if p.suffix.lower() == ".zip":
            _, sets = _unzip_audio(p, tmp / "x")
            if not sets:
                raise HTTPException(400, "No .als found in the zip.")
            p = sets[0]
        info = als.read_set(p)
        if any(t["name"] == "SONG" for t in info["tracks"]):
            return {"updated": als.update_from_set(lib, p)}
        return {"created": als.import_project(lib, p)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ setlists
@app.get("/api/setlists")
def setlists():
    return lib.list_setlists()


@app.post("/api/setlists")
async def new_setlist(req: Request):
    b = await req.json()
    sl = lib.new_setlist(b.get("name") or "New setlist", b.get("date", ""))
    if b.get("songs"):
        sl["songs"] = b["songs"]
        lib.save_setlist(sl)
    return sl


def _live_songs(sl: dict) -> list[str]:
    have = {s["id"] for s in lib.list_songs()}
    return [sid for sid in sl["songs"] if sid in have]


@app.get("/api/setlists/{lid}")
def get_setlist(lid: str):
    try:
        return lib.setlist(lid)
    except KeyError:
        raise HTTPException(404)


@app.put("/api/setlists/{lid}")
async def put_setlist(lid: str, req: Request):
    b = await req.json()
    b["id"] = lid
    return lib.save_setlist(b)


@app.delete("/api/setlists/{lid}")
def del_setlist(lid: str):
    p = lib.root / "setlists" / f"{lid}.json"
    lib.snapshot("setlist", lid, p.read_text(), "deleted")
    p.unlink()
    return {"ok": True}


@app.post("/api/setlists/{lid}/export")
def export_setlist(lid: str):
    sl = lib.setlist(lid)
    songs = _live_songs(sl)
    if not songs:
        raise HTTPException(400, "This setlist has no songs.")
    _ensure_tempo_mode(songs)
    p = als.export(lib, songs, lib.root / "exports", als._safe(sl["name"]), lib.settings())
    engine.load_setmap(p.with_suffix(".setmap.json"))
    return {"path": str(p)}


@app.get("/api/setlists/{lid}/pdf")
def setlist_pdf(lid: str):
    sl = dict(lib.setlist(lid))
    sl["songs"] = _live_songs(sl)
    out = lib.root / "exports" / f"{als._safe(sl['name'])}.pdf"
    extras.setlist_pdf(lib, sl, out)
    return FileResponse(out, media_type="application/pdf", filename=out.name)


@app.get("/api/setlists/{lid}/chordpro.zip")
def setlist_charts(lid: str):
    sl = lib.setlist(lid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, sid in enumerate(_live_songs(sl)):
            s = lib.song(sid)
            z.writestr(f"{i + 1:02d} {als._safe(s['title'])}.cho", extras.chordpro(s))
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{als._safe(sl["name"])} charts.zip"'})


@app.get("/api/setlists/{lid}/vocals.zip")
def setlist_vocals(lid: str):
    sl = lib.setlist(lid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for i, sid in enumerate(_live_songs(sl), 1):
            s = lib.song(sid)
            stems_dir = lib.song_dir(sid) / "stems"
            for st in s.get("stems") or []:
                if st.get("group") == "Vocals" or "vocal" in (st.get("display_name") or st["file"]).lower():
                    p = stems_dir / st["file"]
                    if p.exists():
                        z.write(p, f"{i:02d} {als._safe(s['title'])} - Vocals{p.suffix}")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{als._safe(sl["name"])} Vocals.zip"'})


@app.post("/api/reveal")
async def reveal(req: Request):
    p = (await req.json())["path"]
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", p])
    return {"ok": True}


@app.post("/api/open-in-live")
async def open_in_live(req: Request):
    p = (await req.json())["path"]
    if sys.platform == "darwin":
        subprocess.Popen(["open", p])
    return {"ok": True}


# ------------------------------------------------------------------ versions
@app.get("/api/versions/{kind}/{ident}")
def versions(kind: str, ident: str):
    return lib.versions(kind, ident)


@app.get("/api/versions/{kind}/{ident}/{stamp}/diff", response_class=PlainTextResponse)
def version_diff(kind: str, ident: str, stamp: str):
    return lib.diff(kind, ident, stamp)


@app.post("/api/versions/{kind}/{ident}/{stamp}/restore")
def version_restore(kind: str, ident: str, stamp: str):
    return lib.restore(kind, ident, stamp)


# ------------------------------------------------------------------ settings & presets
@app.get("/api/settings")
def get_settings():
    s = lib.settings()
    s.pop("pco_secret", None)
    return s


@app.put("/api/settings")
async def put_settings(req: Request):
    b = await req.json()
    cur = lib.settings()
    cur.update({k: v for k, v in b.items() if k != "pco_secret" or v})
    lib.save_settings(cur)
    engine.settings = cur
    return get_settings()


@app.get("/api/presets")
def get_presets():
    return lib.presets()


@app.put("/api/presets")
async def put_presets(req: Request):
    lib.save_presets(await req.json())
    return lib.presets()


# ------------------------------------------------------------------ Planning Center
@app.post("/api/pco/plans")
async def pco_plans(req: Request):
    b = await req.json()
    st = lib.settings()
    if b.get("app_id"):
        st["pco_app_id"], st["pco_secret"] = b["app_id"], b["secret"]
        lib.save_settings(st)
    if not st.get("pco_app_id"):
        raise HTTPException(400, "Enter your Planning Center personal access token first.")
    sess = extras.pco_session(st["pco_app_id"], st["pco_secret"])
    return await asyncio.to_thread(extras.pco_upcoming_plans, sess)


@app.post("/api/pco/import")
async def pco_import(req: Request):
    b = await req.json()
    st = lib.settings()
    sess = extras.pco_session(st["pco_app_id"], st["pco_secret"])
    items = await asyncio.to_thread(extras.pco_plan_songs, sess, b["service_type_id"], b["plan_id"])
    matches = extras.match_songs(lib, [i["title"] for i in items])
    for m, i in zip(matches, items):
        m.update({"key": i["key"], "arrangement": i["arrangement"]})
    sl = lib.new_setlist(b.get("name") or "Planning Center plan", b.get("date", ""))
    sl["songs"] = [m["song_id"] for m in matches if m["song_id"]]
    sl["notes"] = "\n".join(f"Not in library: {m['title']}" for m in matches if not m["song_id"])
    sl["pco"] = {"service_type_id": b["service_type_id"], "plan_id": b["plan_id"], "items": matches}
    lib.save_setlist(sl)
    return sl


# ------------------------------------------------------------------ tools
@app.post("/api/tools/ltc")
async def tool_ltc(req: Request):
    b = await req.json()
    out = Path(tempfile.mkdtemp()) / f"LTC {b.get('start', '01:00:00:00').replace(':', '-')} {b.get('fps', 30)}fps.wav"
    await asyncio.to_thread(render.standalone_ltc, out, b.get("start", "01:00:00:00"), float(b.get("seconds", 300)),
                            b.get("fps", 30), int(b.get("sr", 48000)))
    return FileResponse(out, media_type="audio/wav", filename=out.name)


@app.post("/api/tools/cue")
async def tool_cue(req: Request):
    b = await req.json()
    out = Path(tempfile.mkdtemp()) / f"{als._safe(b['text'])}.wav"
    await asyncio.to_thread(render.standalone_cue, out, b["text"], int(b.get("sr", 48000)), b.get("voice") or lib.settings()["cue_voice"])
    return FileResponse(out, media_type="audio/wav", filename=out.name)


@app.get("/api/tools/voices")
def voices():
    if sys.platform != "darwin":
        return ["Samantha"]
    r = subprocess.run(["say", "-v", "?"], capture_output=True, text=True)
    return [line.split("  ")[0].strip() for line in r.stdout.splitlines() if "en_" in line]


@app.post("/api/tools/ltc-check")
async def ltc_check(files: list[UploadFile] = File(...), fps: str = "30"):
    import soundfile as sf
    data, sr = sf.read(io.BytesIO(await files[0].read()), dtype="float32", always_2d=True)
    f = fps if fps == "29.97df" else int(fps)
    best = None
    for ch in range(data.shape[1]):
        frames = render.ltcmod.decode(data[:, ch], sr, f)
        if frames and (best is None or len(frames) > len(best[1])):
            best = (ch, frames)
    if not best:
        return {"ok": False, "message": "No LTC found at that frame rate."}
    ch, frames = best
    nums = [render.ltcmod.tc_to_frames(*t, f) for _, t in frames]
    gaps = sum(1 for a, b in zip(nums, nums[1:]) if b - a != 1)
    return {"ok": True, "channel": ch + 1, "first": render.ltcmod.fmt_tc(frames[0][1]), "last": render.ltcmod.fmt_tc(frames[-1][1]),
            "frames": len(frames), "discontinuities": gaps}


# ------------------------------------------------------------------ sync, charts, monitor
@app.get("/api/sync/state")
def sync_state():
    s = engine.state()
    s["midi"] = loop_ref.get("midi")
    return s


@app.post("/api/sync/setmap")
async def sync_setmap(req: Request):
    p = Path((await req.json())["path"])
    engine.load_setmap(p.with_suffix(".setmap.json") if p.suffix == ".als" else p)
    return {"ok": True}


@app.post("/api/sync/manual")
async def sync_manual(req: Request):
    """Drive the charts by hand (rehearsal, or when Live isn't sending clock)."""
    b = await req.json()
    engine.manual = None if b.get("off") else {"song_id": b.get("song_id"), "section_index": b.get("section_index", 0),
                                                "setlist_id": b.get("setlist_id")}
    engine._push()
    return engine.state()


@app.get("/api/monitor")
def monitor():
    return {"midi": [{"t": t, "hex": h} for t, h in engine.monitor], "bpm": engine.transport.bpm,
            "playing": engine.transport.playing, "beat": engine.transport.beat, "timecode": engine.timecode(),
            "ports": loop_ref.get("midi")}


@app.get("/api/midi/ports")
def midi_ports():
    try:
        import mido
        return {"inputs": mido.get_input_names(), "outputs": mido.get_output_names()}
    except Exception as e:
        return {"inputs": [], "outputs": [], "error": str(e)}


@app.get("/api/charts/{lid}")
def charts_data(lid: str):
    """Everything an iPad needs for a setlist: per-song sections, chords, lyrics."""
    sl = lib.setlist(lid)
    out = []
    for sid in _live_songs(sl):
        s = lib.song(sid)
        out.append({"id": sid, "title": s["title"], "artist": s.get("artist", ""), "key": s.get("key", ""),
                    "bpm": s["tempo_map"][0]["bpm"], "meter": s.get("meter"), "sections": s.get("sections") or [],
                    "chords": s.get("chords") or [], "lyrics": s.get("lyrics") or [], "notes": s.get("notes", "")})
    return {"setlist": sl, "songs": out}


@app.get("/api/network")
def network():
    import qrcode
    import qrcode.image.svg
    ip = local_ip()
    url = f"http://{ip}:{PORT}/charts"
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return {"url": url, "bonjour": f"http://{socket.gethostname().split('.')[0]}.local:{PORT}/charts",
            "qr_svg": buf.getvalue().decode()}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    sockets.add(websocket)
    try:
        await websocket.send_text(json.dumps(engine.state(), default=float))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        sockets.discard(websocket)


def main():
    global PORT
    import uvicorn
    from .app import _pick_port
    PORT, already = _pick_port(PORT)
    if "--open" in sys.argv and sys.platform == "darwin":
        subprocess.Popen(["sh", "-c", f"sleep 1.2; open http://127.0.0.1:{PORT}/"])
    if already:
        return
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
