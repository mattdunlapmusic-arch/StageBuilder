import json, sys, gzip, warnings, collections
warnings.filterwarnings("ignore")
from pathlib import Path
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stagebuilder.store import Library
from stagebuilder import analysis, als
from tests.synth_song import build


def make_song(lib, title, bpm, lead, d):
    truth = build(d, bpm=bpm, lead_silence=lead)
    s = lib.new_song(title)
    for f in sorted(d.glob("*.wav")):
        lib.add_stem(s["id"], f)
    s = lib.song(s["id"])
    r = analysis.analyze(s["stems"], lib.song_dir(s["id"]) / "stems")
    s.update({k: r[k] for k in ("tempo_map", "meter", "offset_sec", "key", "sections", "chords", "duration_sec")})
    s["presets"] = [{"device": "Rev2", "bar": "start", "program": 12, "bank_msb": 0, "bank_lsb": 2, "name": "Warm Pad"}]
    s["lyrics"] = [{"beat": 16.0, "text": "First line"}, {"beat": 32.0, "text": "Second line"}]
    lib.save_song(s)
    return s


def validate(path: Path):
    root = ET.fromstring(gzip.open(path).read())
    ls = root.find("LiveSet")
    ids = [int(n.get("Id")) for n in root.iter() if "Id" in n.attrib and n.find("LockEnvelope") is not None]
    dup = [i for i, c in collections.Counter(ids).items() if c > 1]
    assert not dup, f"duplicate pointee ids {dup[:5]}"
    assert int(ls.find("NextPointeeId").get("Value")) > max(ids)
    tids = [t.get("Id") for t in ls.find("Tracks")]
    assert len(tids) == len(set(tids))
    # every return track has a send on every track
    n_ret = len(ls.findall("Tracks/ReturnTrack"))
    for t in ls.find("Tracks"):
        if t.tag in ("AudioTrack", "MidiTrack"):
            assert len(t.findall("DeviceChain/Mixer/Sends/TrackSendHolder")) == n_ret, t.find("Name/EffectiveName").get("Value")
    # every sample exists relative to the project
    proj = path.parent
    files = 0
    live12 = ls.find("MainTrack") is not None
    for fr in root.iter("FileRef"):
        rp = fr.find("RelativePath")
        if rp is None:
            continue
        if rp.get("Value") is not None:  # Live 11+
            assert len(rp) == 0, "Live 11+ RelativePath must not have children (Live reports the set as corrupt)"
            rel = Path(rp.get("Value"))
            if not rel.parts:
                continue
            assert Path(fr.find("Path").get("Value")).exists(), fr.find("Path").get("Value")
        elif fr.find("Name") is not None:
            rel = Path(*[e.get("Dir") for e in rp], fr.find("Name").get("Value"))
        else:
            continue
        if str(rel).startswith("Samples/Imported"):
            assert (proj / rel).exists(), rel
            files += 1
    assert files > 0
    bad = [n.tag for n in root.iter() if "Value" in n.attrib and len(n)]
    assert not bad, f"elements with Value and children (Live: 'Base types can't have children'): {bad[:5]}"
    # clip XML must match the set version
    for c in root.iter("AudioClip"):
        assert (c.find("Color") is not None) == live12, "clip from the wrong Live version"
    return root, files


def test_roundtrip(tmp=Path("/tmp/sb_export")):
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    lib = Library(tmp / "lib")
    a = make_song(lib, "Song A", 92.0, 1.3, tmp / "a")
    b = make_song(lib, "Song B", 128.0, 0.4, tmp / "b")
    for fmt in ("plain", "ableset", "setlist"):
        st = lib.settings(); st["locator_format"] = fmt
        path = als.export(lib, [a["id"], b["id"]], tmp / "out", f"Set {fmt}", st)
        root, files = validate(path)
        locs = [(l.find("Time").get("Value"), l.find("Name").get("Value")) for l in root.iter("Locator")]
        print(fmt, path.name, "samples", files, "locators", len(locs), locs[:4])
    info = als.read_set(path)
    names = [t["name"] for t in info["tracks"]]
    kinds = [t["kind"] for t in info["tracks"]]
    if "ReturnTrack" in kinds:
        assert all(k == "ReturnTrack" for k in kinds[kinds.index("ReturnTrack"):]), kinds
    print("tracks", names)
    assert names[:5] == ["SONG", "SECTIONS", "CLICK", "CUES", "LTC"], names
    # timing: map each stem's bar-0 audio second through its warp markers and check it lands on bar 0
    for s in (lib.song(a["id"]), lib.song(b["id"])):
        meta = None
        for t in info["tracks"]:
            if t["name"] == "SONG":
                meta = next(json.loads(c["annotation"]) for c in t["clips"] if json.loads(c["annotation"])["song_id"] == s["id"])
        root = als.read_als(path).getroot()
        for c in root.iter("AudioClip"):
            if not c.find("Name").get("Value") in [st["name"] for st in s["stems"]]:
                continue
            f = als._clip_file(c) or ""
            if f"/{s['title']}/" not in "/" + f:
                continue
            marks = [(float(m.get("SecTime")), float(m.get("BeatTime"))) for m in c.iter("WarpMarker")]
            (s0, b0), (s1, b1) = marks[0], marks[-1]
            beat_in_clip = b0 + (s["offset_sec"] - s0) * (b1 - b0) / (s1 - s0)
            arr = float(c.get("Time")) + beat_in_clip
            assert abs(arr - meta["bar0"]) < 1e-6, (s["title"], arr, meta["bar0"])
    print("stem bar 0 lands on click bar 0 for every clip")
    # simulate an edit in Live: rename a section and change tempo, then re-import
    tree = als.read_als(path)
    for t in tree.getroot().find("LiveSet/Tracks"):
        if als.Builder._track_name(t) == "SECTIONS":
            c = next(t.iter("MidiClip"))
            c.find("Name").set("Value", "Verse Renamed")
            break
    als.write_als(tree, path)
    updated = als.update_from_set(lib, path)
    assert a["id"] in updated
    secs = lib.song(a["id"])["sections"]
    print("after re-import", [(s["name"], s["start_bar"], s["bars"]) for s in secs])
    assert secs[0]["name"] == "Verse Renamed"
    assert [(s["start_bar"], s["bars"]) for s in secs] == [(s["start_bar"], s["bars"]) for s in a["sections"]]
    assert lib.versions("song", a["id"]), "snapshot missing"
    return path


if __name__ == "__main__":
    test_roundtrip()
    print("OK")
