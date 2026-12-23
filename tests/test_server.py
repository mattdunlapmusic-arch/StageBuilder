"""Drive the HTTP API end to end the way the UI does."""
import json, sys, warnings, zipfile, io, shutil
warnings.filterwarnings("ignore")
from pathlib import Path
import os
os.environ["SB_LIBRARY"] = "/tmp/sblib_api"
shutil.rmtree("/tmp/sblib_api", ignore_errors=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from stagebuilder import server
from tests.synth_song import build

def run():
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        d = Path("/tmp/sb/api"); build(d, bpm=92.0, lead_silence=1.3)
        sid = c.post("/api/songs", json={"title": "Total Praise Test", "artist": "Synthetic"}).json()["id"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for f in d.glob("*.wav"): z.write(f, f"stems/{f.name}")
            z.writestr("__MACOSX/._junk.wav", b"x")
        r = c.post(f"/api/songs/{sid}/stems", files=[("files", ("stems.zip", buf.getvalue(), "application/zip"))]).json()
        print("stems", [(s["file"], s["group"]) for s in r["added"]]); assert len(r["added"]) == 3
        s = c.post(f"/api/songs/{sid}/analyze", json={}).json()
        print("analyzed", s["tempo_map"], s["key"], [(x["name"], x["bars"]) for x in s["sections"]])
        s = c.post(f"/api/songs/{sid}/lyrics", json={"text": "[Verse 1]\nLine one of the verse\nLine two of the verse\n[Chorus 1]\nChorus line here\nAnother chorus line"}).json()
        print("lyrics", [(l["beat"], l["text"]) for l in s["lyrics"]]); assert len(s["lyrics"]) == 4
        s["presets"] = [{"device": "Rev2", "bar": "start", "program": 4, "bank_msb": 0, "bank_lsb": 1, "name": "Moog Bass"},
                        {"device": "Jupiter-80", "bar": 12, "program": 20, "bank_msb": 87, "bank_lsb": 64, "name": "Strings"}]
        s["title"] = "Total Praise Test"
        assert c.put(f"/api/songs/{sid}", json=s).status_code == 200
        cho = c.get(f"/api/songs/{sid}/chordpro").text; print(cho[:300])
        assert "{start_of_verse: Verse 1}" in cho and "[Eb]" in cho
        print(c.get(f"/api/songs/{sid}/lyrics.lrc").text.splitlines()[:3])
        lid = c.post("/api/setlists", json={"name": "Sunday Test", "songs": [sid, sid]}).json()["id"]
        exp = c.post(f"/api/setlists/{lid}/export").json(); print("export", exp)
        assert Path(exp["path"]).exists() and Path(exp["path"]).with_suffix(".setmap.json").exists()
        pdf = c.get(f"/api/setlists/{lid}/pdf"); assert pdf.content[:4] == b"%PDF"; print("pdf bytes", len(pdf.content))
        zipc = c.get(f"/api/setlists/{lid}/chordpro.zip"); print("charts zip", zipfile.ZipFile(io.BytesIO(zipc.content)).namelist())
        ltc = c.post("/api/tools/ltc", json={"start": "02:00:00:00", "fps": 25, "seconds": 5})
        chk = c.post("/api/tools/ltc-check?fps=25", files=[("files", ("l.wav", ltc.content, "audio/wav"))]).json(); print("ltc check", chk)
        assert chk["ok"] and chk["discontinuities"] == 0 and chk["first"].startswith("02:00:00")
        cue = c.post("/api/tools/cue", json={"text": "Chorus"}); assert cue.content[:4] == b"RIFF"
        vs = c.get(f"/api/versions/song/{sid}").json(); print("versions", len(vs), vs[-1]["label"])
        diff = c.get(f"/api/versions/song/{sid}/{vs[0]['stamp']}/diff").text; assert "@@" in diff
        net = c.get("/api/network").json(); print(net["url"], net["bonjour"], "qr", net["qr_svg"][:40])
        ch = c.get(f"/api/charts/{lid}").json(); print("charts songs", len(ch["songs"]), "chords", len(ch["songs"][0]["chords"]))
        # manual chart drive reaches websocket clients
        with c.websocket_connect("/ws") as ws:
            first = json.loads(ws.receive_text())
            c.post("/api/sync/manual", json={"song_id": sid, "section_index": 2, "setlist_id": lid})
            msg = json.loads(ws.receive_text()); print("ws", msg); assert msg["section_index"] == 2
        # simulate Live clock: start, run 2 bars + 1 beat at 92 bpm through the engine and locate
        eng = server.engine; eng.manual = None
        eng.load_setmap(Path(exp["path"]).with_suffix(".setmap.json"))
        t = 0.0; eng.transport.feed([0xFA], t)
        for i in range(24 * 9):
            t += 60 / 92 / 24; eng.transport.feed([0xF8], t)
        st = eng.state(); print("clock state", {k: st[k] for k in ("title", "section", "bar", "beat_in_bar")}, "tc", eng.timecode())
        assert st["section"] == "Intro" and abs(st["bar"] - 1.25) < 0.02  # +1/24 beat: interpolation runs on wall time, the test feeds fake time
        eng.transport.feed([0xF2, (64 * 4 * 4 + 4 * 4) & 0x7F, ((64 * 4 * 4 + 4 * 4) >> 7) & 0x7F], t)  # SPP: beat 68 = bar 16
        st = eng.state(); print("after SPP", st["section"], st["bar"], eng.timecode())
        for p in ("/", "/charts", "/static/app.js", "/static/style.css", "/static/charts.html"):
            assert c.get(p).status_code == 200, p
        print("pages ok")

if __name__ == "__main__":
    run(); print("OK")
