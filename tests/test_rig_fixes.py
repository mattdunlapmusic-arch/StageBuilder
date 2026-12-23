"""Regression tests from the Stems Show Set review (2026-12-11):
full Drums stem doubled the split kit, and CLICK/CUES/LTC all went to Main."""
import gzip, os, sys, shutil, warnings
warnings.filterwarnings("ignore")
from pathlib import Path
os.environ["SB_LIBRARY"] = "/tmp/sb_rig/lib"
shutil.rmtree("/tmp/sb_rig", ignore_errors=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xml.etree.ElementTree as ET
from stagebuilder import als, analysis
from stagebuilder.store import Library, DEFAULT_SETTINGS
from tests.synth_song import build
from tests.test_export import validate


def tracks(path):
    ls = ET.fromstring(gzip.open(path).read()).find("LiveSet")
    return {t.find("Name/EffectiveName").get("Value"): t for t in ls.find("Tracks")}


def disabled(t):
    return [c.find("Disabled").get("Value") == "true" for c in t.iter("AudioClip")]


def run():
    lib = Library("/tmp/sb_rig/lib")
    d = Path("/tmp/sb_rig/a"); build(d, bpm=100.0, lead_silence=1.0)
    src = sorted(d.glob("*.wav"))[0]
    kit = Path("/tmp/sb_rig/kit"); kit.mkdir(parents=True)
    for n in ("Drums", "Kick", "Snare", "Hi-Hat"):
        shutil.copy(src, kit / f"Song - {n.lower()}.wav")
    split = lib.new_song("Split Kit")
    for f in sorted(d.glob("*.wav")) + sorted(kit.glob("*.wav")):
        lib.add_stem(split["id"], f)
    full_only = lib.new_song("Full Kit Only")
    for f in sorted(d.glob("*.wav")) + [kit / "Song - drums.wav"]:
        lib.add_stem(full_only["id"], f)
    ids = []
    for s in (split, full_only):
        s = lib.song(s["id"])
        for st in s["stems"]:
            st["display_name"] = st["name"].split(" - ")[-1].title() if " - " in st["name"] else st.get("display_name")
        r = analysis.analyze(s["stems"], lib.song_dir(s["id"]) / "stems")
        s.update({k: r[k] for k in ("tempo_map", "meter", "offset_sec", "key", "sections", "chords", "duration_sec")})
        lib.save_song(s); ids.append(s["id"])

    # 1. full Drums stem is disabled only in the song that also has the split kit
    settings = dict(DEFAULT_SETTINGS)
    settings.update({"outputs": {"CLICK": "Ext 3/4", "CUES": "Ext 3/4", "LTC": "Master", "Stems": "Master"}, "ltc_enabled": False})
    p = als.export(lib, ids, Path("/tmp/sb_rig/out"), "Rig", settings)
    validate(p)
    t = tracks(p)
    assert disabled(t["Drums"]) == [True, False], disabled(t["Drums"])
    assert not any(disabled(t["Kick"])) and not any(disabled(t["Snare"])), "split kit must stay on"
    print("full Drums disabled only where the split kit exists")

    # 2. CLICK/CUES routed to Ext 3/4, LTC muted, stems on Main
    for n in ("CLICK", "CUES"):
        r = t[n].find("DeviceChain/AudioOutputRouting")
        assert r.find("Target").get("Value") == "AudioOut/External/S1" and r.find("LowerDisplayString").get("Value") == "3/4", n
    assert t["LTC"].find("DeviceChain/Mixer/Speaker/Manual").get("Value") == "false"
    assert t["Kick"].find("DeviceChain/AudioOutputRouting/Target").get("Value") == "AudioOut/Main"
    print("CLICK/CUES on Ext 3/4, LTC muted, stems on Main")

    # 3. LTC is muted by default (ltc_muted); it plays only when asked for
    p2 = als.export(lib, ids, Path("/tmp/sb_rig/out2"), "Default", dict(DEFAULT_SETTINGS))
    assert tracks(p2)["LTC"].find("DeviceChain/Mixer/Speaker/Manual").get("Value") == "false"
    on = dict(DEFAULT_SETTINGS); on.update({"ltc_muted": False, "ltc_enabled": True})
    p3 = als.export(lib, ids, Path("/tmp/sb_rig/out3"), "LtcOn", on)
    assert tracks(p3)["LTC"].find("DeviceChain/Mixer/Speaker/Manual").get("Value") == "true"
    print("LTC muted by default, on only when ltc_muted is False")

    # 4. STUTTER: template has STUTTER MIDI (controller -> Stutter Edit on STUTTER) and STUTTER
    #    (audio track holding Stutter Edit), plus a plain audio track routed into STUTTER, the way
    #    a performer would build it. Export renumbers tracks, so every route must be remapped.
    import copy
    from stagebuilder.als import read_als, write_als, TEMPLATES
    tpl = read_als(TEMPLATES / "live12_base.als")
    ls = tpl.getroot().find("LiveSet")
    trk = ls.find("Tracks")
    midi = next(x for x in trk if x.tag == "MidiTrack")
    audio = next(x for x in trk if x.tag == "AudioTrack")
    for x in list(trk):
        if x.tag in ("MidiTrack", "AudioTrack"):
            trk.remove(x)
    def named(src, tid, name):
        n = copy.deepcopy(src); n.set("Id", str(tid))
        n.find("Name/EffectiveName").set("Value", name); n.find("Name/UserName").set("Value", name)
        return n
    sm, bus, plain = named(midi, 12, "STUTTER MIDI"), named(audio, 8, "STUTTER"), named(audio, 14, "3-Audio")
    sm.find("DeviceChain/MidiInputRouting/Target").set("Value", "MidiIn/External.Dev:My Pads/-1")
    sm.find("DeviceChain/MidiOutputRouting/Target").set("Value", "MidiOut/Track.8/DeviceIn.0.1")
    bus.find("DeviceChain/AudioInputRouting/Target").set("Value", "AudioIn/Track.14/PostFxOut")
    ET.SubElement(bus.find("DeviceChain/DeviceChain/Devices"), "AuPluginDevice", {"Id": "0"})  # stand-in for Stutter Edit
    plain.find("DeviceChain/AudioOutputRouting/Target").set("Value", "AudioOut/Track.8/TrackIn")
    for n in (sm, bus, plain):
        trk.insert(0, n)
    tp = Path("/tmp/sb_rig/user_template.als"); write_als(tpl, tp)
    st4 = dict(settings); st4.update({"carry_tracks": ["STUTTER MIDI", "STUTTER"], "stutter_bus": "STUTTER"})
    p4 = als.export(lib, ids, Path("/tmp/sb_rig/out4"), "Stutter", st4, template=tp)
    validate(p4)
    t4 = tracks(p4)
    out = lambda n: t4[n].find("DeviceChain/AudioOutputRouting/Target").get("Value")
    bus_id = t4["STUTTER"].get("Id")
    assert t4["STUTTER MIDI"].find("DeviceChain/MidiOutputRouting/Target").get("Value") == f"MidiOut/Track.{bus_id}/DeviceIn.0.1"
    assert t4["STUTTER MIDI"].find("DeviceChain/MidiInputRouting/Target").get("Value") == "MidiIn/External.Dev:My Pads/-1"
    assert t4["STUTTER"].find("DeviceChain/DeviceChain/Devices/AuPluginDevice") is not None
    assert out("STUTTER") == "AudioOut/Main"
    for n in ("Kick", "Snare", "Vocals" if "Vocals" in t4 else "Kick"):
        assert out(n) == f"AudioOut/Track.{bus_id}/TrackIn", (n, out(n))
    assert out("CLICK").startswith("AudioOut/External") and out("CUES").startswith("AudioOut/External")
    assert out("LTC") == "AudioOut/Main", out("LTC")
    # no stem copied Stutter Edit, no MIDI track listens to the pads, nothing points at a dead id
    ids_now = {x.get("Id") for x in t4.values()}
    for n, x in t4.items():
        if n not in ("STUTTER",):
            assert x.find("DeviceChain/DeviceChain/Devices/AuPluginDevice") is None, n
        if x.tag == "MidiTrack" and n != "STUTTER MIDI":
            assert "My Pads" not in (x.find("DeviceChain/MidiInputRouting/Target").get("Value") or ""), n
        for tag in ("AudioInputRouting", "AudioOutputRouting", "MidiOutputRouting"):
            r = x.find(f"DeviceChain/{tag}/Target")
            v = r.get("Value") if r is not None else ""
            if "/Track." in v:
                assert v.split("/Track.")[1].split("/")[0] in ids_now, (n, v)
    assert "STUTTER" not in tracks(p)  # no template, no STUTTER
    print("STUTTER: pads -> Stutter Edit, stems -> STUTTER Track In, click/cues/LTC stay off it, no stray copies")


if __name__ == "__main__":
    run(); print("OK")
