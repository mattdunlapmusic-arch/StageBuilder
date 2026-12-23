"""Tempo that follows a live drummer (2026-12-11): one BPM drifted 50-200 ms over real records."""
import os, sys, warnings
os.environ.setdefault("SB_NO_USER_TEMPLATE", "1")
warnings.filterwarnings("ignore")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from stagebuilder import analysis as A

SR = A.SR


def drums(beat_times, dur):
    """Kick on 1 and 3, snare on 2 and 4, open hats on every "and" (the trap that pulls trackers offbeat)."""
    kick = np.zeros(int(dur * SR), np.float32); snare = kick.copy(); hat = kick.copy()
    t = np.arange(int(0.05 * SR)) / SR
    k = (np.sin(2 * np.pi * 60 * t) * np.exp(-t * 60)).astype(np.float32)
    rng = np.random.default_rng(1)
    s = (rng.standard_normal(len(t)) * np.exp(-t * 80)).astype(np.float32)
    h = (rng.standard_normal(len(t)) * np.exp(-t * 40) * 0.8).astype(np.float32)
    for i, b in enumerate(beat_times):
        j = int(b * SR)
        if j + len(t) >= len(kick):
            break
        (kick if i % 2 == 0 else snare)[j:j + len(t)] += k if i % 2 == 0 else s
        if i + 1 < len(beat_times):
            m = int((b + beat_times[i + 1]) / 2 * SR)
            if m + len(t) < len(hat):
                hat[m:m + len(t)] += h
    return kick, snare, hat


def run():
    dur, bpm, off = 120.0, 100.0, 1.0
    # drummer speeds up 100 -> 103 BPM and wobbles: one tempo drifts far off by the end
    beats, t, i = [], off, 0
    while t < dur - 0.5:
        beats.append(t); local = bpm * (1 + 0.03 * t / dur) * (1 + 0.006 * np.sin(i / 9)); t += 60 / local; i += 1
    beats = np.array(beats)
    kick, snare, hat = drums(beats, dur)
    r = A.follow_tempo(kick + snare, bpm, off, 4, dur, anchor=kick)
    assert r and r["mode"] == "follow", r
    db = [r["offset_sec"]]
    for x in r["tempo_map"]:
        db.append(db[-1] + 4 * 60 / x["bpm"])
    db = np.array(db[:len(beats[::4])]); truth = beats[::4][:len(db)]
    err = np.abs(db - truth) * 1000
    assert np.percentile(err, 95) < 15, (err.max(), np.percentile(err, 95))
    print(f"drifting drummer: downbeats within {np.percentile(err, 95):.1f} ms (95th pct), one tempo drifted {r['drift_const_ms']:.0f} ms")
    # open hats on the "and" must not pull the grid offbeat, even when given the whole kit
    r2 = A.follow_tempo(kick + snare + hat, bpm, off, 4, dur)
    assert r2 is None or abs(r2["offset_sec"] - off) < 0.06, r2 and r2["offset_sec"]
    print("open hats on the 'and' do not move bar 1 offbeat")
    # a steady programmed groove keeps one tempo
    steady = off + np.arange(int((dur - off - 1) * bpm / 60)) * 60 / bpm
    k2, s2, _ = drums(steady, dur)
    assert A.follow_tempo(k2 + s2, bpm, off, 4, dur, anchor=k2) is None
    print("steady groove keeps one tempo")


def run_app():
    """Tempo modes built in: whole (default), follow, fixed; export catches old songs."""
    import shutil, gzip, soundfile as sf
    import xml.etree.ElementTree as ET
    os.environ["SB_LIBRARY"] = "/tmp/sb_dyn/lib"
    shutil.rmtree("/tmp/sb_dyn", ignore_errors=True)
    from stagebuilder.store import Library
    from stagebuilder import server, als
    server.lib = lib = Library("/tmp/sb_dyn/lib")
    assert lib.settings()["tempo_mode"] == "whole"
    dur, bpm, off = 90.0, 100.0, 1.0
    beats, t = [], off
    while t < dur - 0.5:
        beats.append(t); t += 60 / (bpm * (1 + 0.03 * t / dur))
    kick, snare, _ = drums(np.array(beats), dur)
    d = Path("/tmp/sb_dyn/src"); d.mkdir(parents=True)
    for n, x in (("Kick", kick), ("Snare", snare)):
        sf.write(d / f"{n}.wav", x, SR)
    s = lib.new_song("Old Import")
    for f in sorted(d.glob("*.wav")):
        lib.add_stem(s["id"], f)
    s = lib.song(s["id"]); s.update({"tempo_map": [{"bar": 0, "bpm": bpm}], "offset_sec": off, "duration_sec": dur}); lib.save_song(s)
    sid = s["id"]

    def tempo_points(p):
        ls = ET.fromstring(gzip.open(p).read()).find("LiveSet")
        tid = next(e for e in ls.iter("Tempo") if e.find("Manual") is not None and e.find("AutomationTarget") is not None).find("AutomationTarget").get("Id")
        ev = [float(e.get("Value")) for env in ls.iter("AutomationEnvelope") if env.find("EnvelopeTarget/PointeeId").get("Value") == tid for e in env.iter("FloatEvent")]
        kick_t = next(tr for tr in ls.find("Tracks") if tr.find("Name/EffectiveName").get("Value") == "Kick")
        return sorted(set(ev)), len(kick_t.find(".//AudioClip").findall(".//WarpMarkers/WarpMarker"))

    # export path: an old song gets the default mode (whole): beat map + one whole-number tempo
    server._ensure_tempo_mode([sid])
    s = lib.song(sid)
    assert len(s["warp_tempo_map"]) > 10 and len(s["tempo_map"]) == 1 and float(s["tempo_map"][0]["bpm"]).is_integer(), s["tempo_map"]
    tempos, markers = tempo_points(als.export(lib, [sid], Path("/tmp/sb_dyn/out"), "Whole", lib.settings()))
    assert tempos == [float(s["tempo_map"][0]["bpm"])] and markers > 10, (tempos, markers)
    print(f"whole: Live plays {tempos[0]:g} BPM steady, stems carry {markers} warp markers from the beat map")
    # follow: tempo automation is the beat map
    s = server._apply_tempo_mode(lib.song(sid), "follow")
    assert len(s["tempo_map"]) == len(s["warp_tempo_map"])
    tempos, markers = tempo_points(als.export(lib, [sid], Path("/tmp/sb_dyn/out2"), "Follow", lib.settings()))
    assert len(tempos) > 5 and markers > 10, (len(tempos), markers)
    print(f"follow: {len(tempos)} distinct tempo values in the automation, click follows the drummer")
    # fixed: one tempo, beat map gone; export leaves a chosen mode alone
    s = server._apply_tempo_mode(lib.song(sid), "fixed")
    assert len(s["tempo_map"]) == 1 and "warp_tempo_map" not in s
    server._ensure_tempo_mode([sid])
    assert "warp_tempo_map" not in lib.song(sid)
    print("fixed: one tempo, no beat map; export respects the choice")
    # back to whole re-tracks
    s = server._apply_tempo_mode(lib.song(sid), "whole")
    assert s.get("warp_tempo_map") and len(s["tempo_map"]) == 1
    print("whole again: beat map rebuilt")


if __name__ == "__main__":
    run(); run_app(); print("OK")
