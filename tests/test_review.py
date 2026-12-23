"""Regression tests for the issues found in the code review."""
import io, os, sys, json, shutil, warnings, zipfile
warnings.filterwarnings("ignore")
from pathlib import Path
os.environ["SB_LIBRARY"] = "/tmp/sb_review/lib"
shutil.rmtree("/tmp/sb_review", ignore_errors=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, soundfile as sf
from stagebuilder import als, analysis, extras
from stagebuilder.store import Library
from tests.synth_song import build, SR
from tests.test_export import validate


def song_from(lib, title, d, extra=None):
    s = lib.new_song(title)
    for f in sorted(d.glob("*.wav")):
        lib.add_stem(s["id"], f)
    for src, name in (extra or []):
        lib.add_stem(s["id"], src, name=name)
    s = lib.song(s["id"])
    r = analysis.analyze(s["stems"], lib.song_dir(s["id"]) / "stems")
    s.update({k: r[k] for k in ("tempo_map", "meter", "offset_sec", "key", "sections", "chords", "duration_sec")})
    lib.save_song(s)
    return lib.song(s["id"])


def click_stem(path, bpm, offset, dur):
    """A click track whose count-in starts 2 bars before bar 1, like a MultiTracks 'Click' stem."""
    x = np.zeros(int(dur * SR), np.float32)
    t = np.arange(int(0.02 * SR)) / SR
    tick = (np.sin(2 * np.pi * 2000 * t) * np.exp(-t * 200)).astype(np.float32)
    b = offset - 8 * 60 / bpm
    while b < dur - 0.1:
        i = int(b * SR)
        if i >= 0:
            x[i:i + len(tick)] += tick
        b += 60 / bpm
    sf.write(path, np.stack([x, x], 1), SR, subtype="PCM_24")


def run():
    lib = Library("/tmp/sb_review/lib")
    d = Path("/tmp/sb_review/a"); truth = build(d, bpm=96.0, lead_silence=6.0)
    click_stem(Path("/tmp/sb_review/click.wav"), 96.0, 6.0, truth["duration"])
    # guide stem: routed to Guide, muted, used for tempo, and its count-in does not move bar 1
    a = song_from(lib, "Same Title", d, [(Path("/tmp/sb_review/click.wav"), "Click.wav")])
    g = next(st for st in a["stems"] if st["file"] == "Click.wav")
    assert g["group"] == "Guide" and g["mute"], g
    assert a["tempo_map"][0]["bpm"] == 96.0 and abs(a["offset_sec"] - 6.0) < 0.01, (a["tempo_map"], a["offset_sec"])
    print("guide stem: grouped, muted, bar 1 at", a["offset_sec"])
    # routing keywords
    assert lib.route_stem("Synth Bass") == "Bass" and lib.route_stem("Bass Guitar") == "Bass" and lib.route_stem("Lead Guitar") == "Guitars"
    # second song with the same title and a duplicate stem display name
    d2 = Path("/tmp/sb_review/b"); build(d2, bpm=120.0, lead_silence=0.5)
    b = song_from(lib, "Same Title", d2)
    b["stems"][1]["display_name"] = b["stems"][0].get("display_name") or b["stems"][0]["name"]
    b["stems"][1]["group"] = b["stems"][0]["group"]
    lib.save_song(b)
    sl = lib.new_setlist("Review"); sl["songs"] = [a["id"], b["id"]]; lib.save_setlist(sl)
    path = als.export(lib, sl["songs"], Path("/tmp/sb_review/out"), "Review", lib.settings())
    root, n = validate(path)
    folders = sorted(p.name for p in (path.parent / "Samples" / "Imported").iterdir())
    assert folders == ["01 Same Title", "02 Same Title"], folders
    names = [als.Builder._track_name(t) for t in root.find("LiveSet/Tracks")]
    dup = b["stems"][0].get("display_name") or b["stems"][0]["name"]
    assert dup in names and f"{dup} 2" in names, names
    print("same titles get separate folders; duplicate stem names get their own track:", folders)
    # exported stems are copies, never links to the library originals
    src = lib.song_dir(a["id"]) / "stems" / a["stems"][0]["file"]
    dst = path.parent / "Samples" / "Imported" / "01 Same Title" / a["stems"][0]["file"]
    assert src.stat().st_ino != dst.stat().st_ino
    # a replaced stem with the same file name is refreshed on the next export
    sf.write(src, np.zeros((SR, 2), np.float32), SR)
    als.export(lib, sl["songs"], Path("/tmp/sb_review/out"), "Review", lib.settings())
    assert sf.info(str(dst)).frames == SR
    print("exported stems are independent copies and refresh when the source changes")
    # muting a stem clip in Live mutes the right song's stem only
    tree = als.read_als(path)
    for c in tree.getroot().iter("AudioClip"):
        if als._clip_file(c).endswith("/02 Same Title/" + b["stems"][2]["file"]):
            c.find("Disabled").set("Value", "true")
    als.write_als(tree, path)
    als.update_from_set(lib, path)
    assert lib.song(b["id"])["stems"][2]["mute"] is True
    assert lib.song(a["id"])["stems"][2]["mute"] is False
    print("re-import mutes only the matching song's stem")
    # deleting a song takes it out of setlists
    lib.delete_song(b["id"])
    assert lib.setlist(sl["id"])["songs"] == [a["id"]]
    # unknown lyric headings are dropped, not shown as lyrics
    s = lib.song(a["id"])
    lines = extras.place_lyrics(s, "[Verse 1]\nhello\n[Pre-Chorus]\nthere\n[Chorus 1]\nall")
    assert [l["text"] for l in lines] == ["hello", "there", "all"] or sorted(l["text"] for l in lines) == ["all", "hello", "there"], lines
    assert not any("[" in l["text"] for l in lines)
    # autosaves that only change the timestamp do not pile up versions
    n0 = len(lib.versions("song", a["id"]))
    for _ in range(5):
        lib.save_song(lib.song(a["id"]))
    assert len(lib.versions("song", a["id"])) == n0
    print("timestamp-only saves add no versions")

    # remote devices: charts only
    from fastapi.testclient import TestClient
    from stagebuilder import server
    with TestClient(server.app, client=("192.168.1.50", 5000)) as remote, TestClient(server.app, client=("127.0.0.1", 5000)) as local:
        assert remote.get("/charts").status_code == 200
        assert remote.get(f"/api/charts/{sl['id']}").status_code == 200
        assert remote.get("/api/setlists").status_code == 200
        assert remote.delete(f"/api/songs/{a['id']}").status_code == 403
        assert remote.post("/api/open-in-live", json={"path": "/"}).status_code == 403
        assert remote.get("/").status_code == 403
        assert local.get("/").status_code == 200
        # zipped Live project dropped on stems imports as a song instead of adding every sample
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.write(path, "Review Project/Review.als")
        r = local.post(f"/api/songs/{a['id']}/stems", files=[("files", ("proj.zip", buf.getvalue(), "application/zip"))]).json()
        assert "updated" in r or "created" in r, r
    print("remote devices get charts only; project zips route to import")


if __name__ == "__main__":
    run(); print("OK")
