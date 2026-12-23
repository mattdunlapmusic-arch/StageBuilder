"""Stem analysis: tempo, beat grid, downbeat, meter, key, sections, chords.

Every result is a best guess. The UI lets you fix half/double tempo, the
relative major/minor key, and section names and lengths, without touching audio.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

SR = 22050
HOP = 512

NOTE_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
MINOR_NAMES = ["Cm", "C#m", "Dm", "Ebm", "Em", "Fm", "F#m", "Gm", "G#m", "Am", "Bbm", "Bm"]
# Krumhansl-Kessler + Temperley blended key profiles (normalized)
KK_MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KK_MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
TEMP_MAJ = np.array([5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0])
TEMP_MIN = np.array([5.0, 2.0, 3.5, 4.5, 2.0, 4.0, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0])
PROF_MAJ = 0.55 * (KK_MAJ / np.linalg.norm(KK_MAJ)) + 0.45 * (TEMP_MAJ / np.linalg.norm(TEMP_MAJ))
PROF_MIN = 0.55 * (KK_MIN / np.linalg.norm(KK_MIN)) + 0.45 * (TEMP_MIN / np.linalg.norm(TEMP_MIN))

PERC_GROUPS = {"Drums"}
HARM_EXCLUDE = {"Drums", "FX", "Guide"}


def _load(paths: list[Path]):
    import librosa
    sigs = []
    for p in paths:
        y, _ = librosa.load(str(p), sr=SR, mono=True)
        sigs.append(y)
    n = max((len(s) for s in sigs), default=0)
    return [np.pad(s, (0, n - len(s))) for s in sigs], n / SR


def _mix(sigs, idx):
    if not idx:
        return None
    return np.sum([sigs[i] for i in idx], axis=0)


def estimate_key(y: np.ndarray) -> tuple[str, float]:
    import librosa
    y_harm = librosa.effects.harmonic(y, margin=2.0) if len(y) > HOP * 4 else y
    chroma = librosa.feature.chroma_cqt(y=y_harm, sr=SR, hop_length=HOP)
    prof = chroma.sum(axis=1)
    prof = prof / (prof.max() or 1)
    best, score, second = None, -2.0, -2.0
    for i in range(12):
        for prof_ref, names in ((PROF_MAJ, NOTE_NAMES), (PROF_MIN, MINOR_NAMES)):
            r = float(np.corrcoef(prof, np.roll(prof_ref, i))[0, 1])
            if r > score:
                second, score, best = score, r, names[i]
            elif r > second:
                second = r
    return best, round(score - second, 3)


CHORD_QUALITIES = {
    "": [0, 4, 7],
    "m": [0, 3, 7],
    "7": [0, 4, 7, 10],
    "maj7": [0, 4, 7, 11],
    "m7": [0, 3, 7, 10],
    "sus4": [0, 5, 7],
    "sus2": [0, 2, 7],
    "dim": [0, 3, 6],
    "5": [0, 7],
}
_COMPLEX_QUALITIES = ("7", "sus4", "sus2", "dim", "5")


def _diatonic_chords(key: str | None) -> set[str]:
    if not key:
        return set()
    is_min = key.endswith("m")
    if is_min:
        if key not in MINOR_NAMES:
            return set()
        root = MINOR_NAMES.index(key)
        # natural + harmonic minor common chords
        degs = [(0, "m"), (0, "m7"), (2, "dim"), (3, ""), (3, "maj7"), (5, "m"), (5, "m7"),
                (7, "m"), (7, ""), (7, "7"), (8, ""), (8, "maj7"), (10, ""), (10, "7")]
    else:
        if key not in NOTE_NAMES:
            return set()
        root = NOTE_NAMES.index(key)
        degs = [(0, ""), (0, "maj7"), (0, "sus4"), (2, "m"), (2, "m7"), (4, "m"), (4, "m7"),
                (5, ""), (5, "maj7"), (7, ""), (7, "7"), (7, "sus4"), (9, "m"), (9, "m7"), (11, "dim")]
    return {NOTE_NAMES[(root + iv) % 12] + q for iv, q in degs}


def _chord_templates():
    names, mats = [], []
    for root in range(12):
        for q, ints in CHORD_QUALITIES.items():
            v = np.zeros(12)
            for k, i in enumerate(ints):
                v[(root + i) % 12] = 1.0 if k < 3 else 0.6
            names.append(NOTE_NAMES[root] + q)
            mats.append(v / np.linalg.norm(v))
    return names, np.array(mats)


def detect_chords(
    y: np.ndarray,
    beat_times: np.ndarray,
    beat_numbers: np.ndarray,
    switch_cost: float = 0.12,
    key: str | None = None,
) -> list[dict]:
    """Chord per beat, smoothed with a Viterbi pass so chords only change when the evidence holds.
    beat_numbers are quarter beats from bar 0."""
    import librosa
    y_harm = librosa.effects.harmonic(y, margin=2.0) if len(y) > HOP * 4 else y
    chroma = librosa.feature.chroma_cqt(y=y_harm, sr=SR, hop_length=HOP)
    frames = np.clip(librosa.time_to_frames(beat_times, sr=SR, hop_length=HOP), 0, chroma.shape[1] - 1)
    names, T = _chord_templates()
    diatonic = _diatonic_chords(key)
    prior_bias = np.array([
        (-0.055 if n.endswith(_COMPLEX_QUALITIES) else 0.0) + (0.035 if n in diatonic else 0.0)
        for n in names
    ])
    names = names + ["N.C."]
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    floor = np.percentile(rms, 95) * 0.05
    obs = []
    for a, b in zip(frames[:-1], frames[1:]):
        b = max(b, a + 1)
        v = chroma[:, a:b].mean(axis=1)
        v = v / (np.linalg.norm(v) or 1)
        sc = (T @ v) + prior_bias
        silent = rms[a:b].mean() < floor
        obs.append(np.r_[sc, 1.0 if silent else 0.0])
    if not obs:
        return []
    O = np.array(obs)
    n, k = O.shape
    score = O[0].copy()
    back = np.zeros((n, k), dtype=int)
    for t in range(1, n):
        best_prev = int(np.argmax(score))
        stay = score
        switch = score[best_prev] - switch_cost
        back[t] = np.where(stay >= switch, np.arange(k), best_prev)
        score = np.maximum(stay, switch) + O[t]
    path = [int(np.argmax(score))]
    for t in range(n - 1, 0, -1):
        path.append(back[t][path[-1]])
    path.reverse()
    out = []
    for t, idx in enumerate(path):
        if not out or out[-1]["chord"] != names[idx]:
            b = float(beat_numbers[t])
            # chroma smears a little ahead; changes usually fall on beat 1 or 3
            if b % 2:
                b = float(np.floor((b + 1) / 2) * 2)
            if out and b <= out[-1]["beat"]:
                out[-1]["chord"] = names[idx]
                continue
            out.append({"beat": b, "chord": names[idx]})
    return out


def _bar_features(y, downbeats):
    import librosa
    chroma = librosa.feature.chroma_cqt(y=y, sr=SR, hop_length=HOP)
    mfcc = librosa.feature.mfcc(y=y, sr=SR, hop_length=HOP, n_mfcc=20, n_mels=64)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    fr = np.clip(librosa.time_to_frames(downbeats, sr=SR, hop_length=HOP), 0, chroma.shape[1] - 1)
    C, M, loud = [], [], []
    for a, b in zip(fr[:-1], fr[1:]):
        b = max(b, a + 1)
        c = chroma[:, a:b].mean(axis=1)
        C.append(c / (np.linalg.norm(c) or 1))
        m = np.r_[mfcc[1:, a:b].mean(axis=1), mfcc[1:, a:b].std(axis=1)]
        M.append(m)
        loud.append(float(rms[a:b].mean()))
    M = np.array(M)
    M = (M - M.mean(axis=0)) / (M.std(axis=0) + 1e-6)
    ll = np.log(np.array(loud) + 1e-6)
    M = np.c_[M, 3 * (ll - ll.mean()) / (ll.std() + 1e-6)]
    return np.array(C), M, np.array(loud)


def _novelty(F, L=4):
    n = len(F)
    Fn = F / (np.linalg.norm(F, axis=1, keepdims=True) + 1e-9)
    S = Fn @ Fn.T
    g = np.outer(np.hanning(2 * L + 2)[1:-1], np.hanning(2 * L + 2)[1:-1])
    K = g * np.kron(np.array([[1, -1], [-1, 1]]), np.ones((L, L)))
    Sp = np.pad(S, L, mode="edge")
    nov = np.array([np.sum(Sp[i:i + 2 * L, i:i + 2 * L] * K) for i in range(n)])
    nov = np.clip(nov, 0, None)
    return nov / (nov.max() or 1), S


def find_sections(y, downbeats, min_bars=4):
    """-> ([(start_bar, bars, cluster_id)], per-bar loudness)."""
    C, M, loud = _bar_features(y, downbeats)
    # drop trailing silent bars
    audible = np.nonzero(loud > loud.max() * 0.03)[0]
    n = int(audible[-1]) + 1 if len(audible) else len(loud)
    C, M, loud = C[:n], M[:n], loud[:n]
    if n < min_bars * 2:
        return [(0, n, 0)], loud
    nov_t, St = _novelty(M)
    nov_c, Sc = _novelty(C)
    # loudness steps, measured directly (cosine similarity above ignores level)
    ll = np.log(loud + 1e-6)
    ld = np.array([abs(ll[max(0, i - 2):i].mean() - ll[i:i + 2].mean()) if 0 < i < n else 0.0 for i in range(n)])
    ld = ld / (ld.max() or 1)
    nov = 0.5 * nov_t + 0.3 * nov_c + 1.0 * ld
    nov = nov / (nov.max() or 1)
    # dynamic programming over boundaries: reward novelty at each boundary and
    # musical phrase lengths, measured from the previous boundary rather than bar 0
    prior = {8: 0.40, 16: 0.35, 4: 0.22, 12: 0.15, 24: 0.05, 32: 0.05, 6: -0.18, 2: -0.75}
    best = np.full(n + 1, -1e9)
    prev = np.zeros(n + 1, dtype=int)
    best[0] = 0.0
    for j in range(1, n + 1):
        for L in range(2, min(32, j) + 1):
            i = j - L
            if best[i] <= -1e8:
                continue
            gain = (nov[i] - 0.52 if i > 0 else 0.0) + prior.get(L, -0.35 if L % 2 else -0.18)
            if j == n and L not in prior:
                gain += 0.15  # the last section may end on an odd bar count
            v = best[i] + gain
            if v > best[j]:
                best[j], prev[j] = v, i
    bounds = [n]
    while bounds[-1] > 0:
        bounds.append(int(prev[bounds[-1]]))
    bounds = bounds[::-1]
    segs = [(a, b - a) for a, b in zip(bounds[:-1], bounds[1:]) if b > a]
    S = 0.6 * St + 0.4 * Sc

    def seg_sim(a1, l1, a2, l2):
        m = min(l1, l2)
        return float(np.mean([S[a1 + i, a2 + i] for i in range(m)])) * (m / max(l1, l2)) ** 0.5
    def cluster(thr):
        labels, reps = [], []
        for a, l in segs:
            sims = [seg_sim(a, l, ra, rl) for ra, rl in reps]
            if sims and max(sims) > thr:
                labels.append(int(np.argmax(sims)))
            else:
                reps.append((a, l))
                labels.append(len(reps) - 1)
        return labels
    # real mixes are less self-similar than clean stems: relax until a song has at most 6 kinds of section
    for thr in (0.8, 0.75, 0.7, 0.65, 0.6, 0.55, 0.5, 0.45, 0.4):
        labels = cluster(thr)
        if len(set(labels)) <= 6:
            break
    out = [(a, l, c) for (a, l), c in zip(segs, labels)]
    return merge_runs(merge_pairs(out)), loud


def merge_runs(segs, max_bars=16):
    """Join back-to-back segments of the same kind (a 16-bar chorus found as 8+8)."""
    out = []
    for a, l, c in segs:
        if out and out[-1][2] == c and out[-1][1] + l <= max_bars:
            out[-1] = (out[-1][0], out[-1][1] + l, c)
        else:
            out.append((a, l, c))
    return out


def merge_pairs(segs):
    """Merge X+Y when every X is followed by Y and every Y is preceded by X (a split phrase)."""
    changed = True
    while changed:
        changed = False
        labels = [c for _, _, c in segs]
        for x in set(labels):
            pos = [i for i, c in enumerate(labels) if c == x]
            if len(pos) < 2 or pos[-1] == len(labels) - 1:
                continue
            ys = {labels[i + 1] for i in pos}
            if len(ys) != 1:
                continue
            y = ys.pop()
            if y == x:
                continue
            ypos = [i for i, c in enumerate(labels) if c == y]
            if any(i == 0 or labels[i - 1] != x for i in ypos):
                continue
            if any(segs[i][1] + segs[i + 1][1] > 8 for i in pos):
                continue
            new = []
            i = 0
            while i < len(segs):
                if i in pos:
                    new.append((segs[i][0], segs[i][1] + segs[i + 1][1], x))
                    i += 2
                else:
                    new.append(segs[i])
                    i += 1
            segs = new
            changed = True
            break
    return segs


def name_sections(segs, loud) -> list[dict]:
    names_for_cluster = {}
    order = ["Verse", "Chorus", "Bridge", "Vamp", "Interlude", "Tag", "Part G", "Part H", "Part I", "Part J"]
    counts: dict[str, int] = {}
    total_cluster = {}
    for _, _, c in segs:
        total_cluster[c] = total_cluster.get(c, 0) + 1
    out = []
    med = float(np.median(loud)) if len(loud) else 0
    for i, (a, l, c) in enumerate(segs):
        seg_loud = float(np.mean(loud[a:a + l])) if len(loud) else 0
        if i == 0 and len(segs) > 2 and (l <= 8 and (seg_loud < med or total_cluster[c] == 1)):
            name = "Intro"
        elif i == len(segs) - 1 and len(segs) > 2 and (total_cluster[c] == 1 or c == segs[0][2]):
            name = "Outro"
        else:
            if c not in names_for_cluster:
                names_for_cluster[c] = order[min(len(names_for_cluster), len(order) - 1)]
            name = names_for_cluster[c]
        counts[name] = counts.get(name, 0) + 1
        out.append({"name": name, "start_bar": int(a), "bars": int(l), "cue": True, "loop": False, "_cluster": int(c)})
    # number repeated names: Verse 1, Verse 2
    for name, cnt in counts.items():
        if cnt > 1 and name not in ("Intro", "Outro"):
            k = 0
            for s in out:
                if s["name"] == name:
                    k += 1
                    s["name"] = f"{name} {k}"
    for s in out:
        s.pop("_cluster")
    return out


def analyze(stems: list[dict], stem_dir: Path, want=("tempo", "key", "sections", "chords"), tempo_mode: str = "whole") -> dict:
    import librosa
    # a click/guide stem is the best tempo source even when muted; it never counts as music
    use = [s for s in stems if not s.get("mute") or s.get("group") == "Guide"]
    paths = [stem_dir / s["file"] for s in use]
    sigs, dur = _load(paths)
    groups = [s.get("group", "Other") for s in use]
    music = [i for i, g in enumerate(groups) if g != "Guide"] or list(range(len(sigs)))
    guide = [i for i, g in enumerate(groups) if g == "Guide"]
    perc = [i for i in music if groups[i] in PERC_GROUPS or groups[i] == "Bass"]
    harm = [i for i in music if groups[i] not in HARM_EXCLUDE]
    full = _mix(sigs, music)
    rhythm = _mix(sigs, guide) if guide else (_mix(sigs, perc) if perc else full)
    tonal = _mix(sigs, harm) if harm else full
    result: dict = {"duration_sec": round(dur, 3), "notes": []}

    # ---- tempo and beats ----
    onset = librosa.onset.onset_strength(y=rhythm, sr=SR, hop_length=HOP)
    tempo, beats = librosa.beat.beat_track(onset_envelope=onset, sr=SR, hop_length=HOP, start_bpm=100, units="time")
    tempo = float(np.atleast_1d(tempo)[0])
    if len(beats) >= 8:
        k = np.arange(len(beats))
        period, t_ref = np.polyfit(k, beats, 1)
        resid = beats - (t_ref + period * k)
        bpm = 60.0 / period
        jitter = float(np.std(resid))
    else:
        bpm, t_ref, period, jitter = tempo, (beats[0] if len(beats) else 0.0), 60.0 / tempo, 1.0
    # snap to 0.5 BPM when close (most tracks are made to a click)
    snapped = round(bpm * 2) / 2
    if abs(snapped - bpm) < 0.15:
        bpm = snapped
        period = 60.0 / bpm
        # re-fit phase with fixed period
        k = np.round((beats - beats[0]) / period)
        t_ref = float(np.median(beats - k * period))
    # refine phase: librosa beat times sit on onset peaks, which run late against the transient
    on = librosa.onset.onset_detect(y=rhythm, sr=SR, hop_length=128, backtrack=True, units="time")
    if len(on):
        k_near = np.round((on - t_ref) / period)
        d = on - (t_ref + k_near * period)
        d = d[np.abs(d) < period / 6]
        if len(d) >= 8:
            t_ref += float(np.median(d))
    if jitter > 0.03:
        result["notes"].append("Beat timing drifts: the stems may not follow a fixed click. Check the tempo.")

    # ---- meter and downbeat ----
    lo = librosa.onset.onset_strength(y=rhythm, sr=SR, hop_length=HOP, fmax=200)
    chroma = librosa.feature.chroma_cqt(y=tonal, sr=SR, hop_length=HOP)
    n_beats = int((dur - t_ref) / period) + 1
    first_k = -int(t_ref / period)
    ks = np.arange(first_k, n_beats)
    bt = t_ref + ks * period
    bt = bt[(bt >= 0) & (bt < dur)]
    bf = np.clip(librosa.time_to_frames(bt, sr=SR, hop_length=HOP), 0, len(lo) - 1)
    accent = lo[bf]
    cb = chroma[:, bf]
    change = np.r_[0, np.linalg.norm(np.diff(cb, axis=1), axis=0)]
    acc = accent / (accent.max() or 1) + change / (change.max() or 1)

    def phase_score(m):
        sc = [acc[p::m].mean() - acc.mean() for p in range(m)]
        return max(sc), int(np.argmax(sc))
    s4, p4 = phase_score(4)
    s3, p3 = phase_score(3)
    if s3 > s4 * 1.35:
        num, phase = 3, p3
        result["notes"].append("Detected 3 beats per bar. If it is 6/8, set the meter to 6/8 and halve the tempo.")
    else:
        num, phase = 4, p4
    downbeats = bt[phase::num]

    # song start: first downbeat at or just before the first sound (pickups land in the count-in)
    rms = librosa.feature.rms(y=full, hop_length=HOP)[0]
    thr = rms.max() * 10 ** (-40 / 20)
    first_sound = float(librosa.frames_to_time(int(np.argmax(rms > thr)), sr=SR, hop_length=HOP))
    cand = downbeats[downbeats >= first_sound - 0.25 * period]
    offset = float(cand[0]) if len(cand) else float(downbeats[0])
    # extend downbeat grid to cover the whole song from bar 0
    db = np.arange(offset, dur + num * period, num * period)
    result["tempo_map"] = [{"bar": 0, "bpm": round(bpm, 2)}]
    result["meter"] = [{"bar": 0, "num": num, "den": 4}]
    result["offset_sec"] = round(offset, 4)
    if perc and tempo_mode in ("whole", "follow"):
        beat_idx = [i for i in perc if any(k in (use[i].get("display_name") or use[i].get("name") or "").lower() for k in ("kick", "snare"))] or perc
        kick_idx = [i for i in beat_idx if "kick" in (use[i].get("display_name") or use[i].get("name") or "").lower()]
        ft = follow_tempo(_mix(sigs, beat_idx), bpm, offset, num, dur, _mix(sigs, kick_idx) if kick_idx else None)
        if ft:
            result["warp_tempo_map"], result["offset_sec"] = ft["tempo_map"], ft["offset_sec"]
            result["tempo_map"] = tempo_map_for_mode(ft["tempo_map"], tempo_mode)
            result["tempo_follow"] = {k: v for k, v in ft.items() if k not in ("tempo_map", "offset_sec")}
            result["tempo_follow"]["mode"] = tempo_mode
            result["notes"].append(f"Drummer drifts ({ft['drift_const_ms']:.0f} ms over the song): beat map built, tempo mode {tempo_mode}.")
    result["tempo_jitter_ms"] = round(min(999.0, jitter * 1000.0), 1)
    result["tempo_lock_pct"] = round(max(0.0, min(100.0, (1.0 - jitter / max(period * 0.25, 0.05)) * 100.0)), 1)

    if "key" in want:
        key, conf = estimate_key(tonal)
        result["key"] = key
        if conf < 0.05:
            result["notes"].append(f"Key {key} is a close call; it may be the relative major or minor.")

    if "sections" in want or "chords" in want:
        # Build exact downbeat & beat timestamps from the final (possibly bar-by-bar) tempo_map
        from .timeline import bar_to_beat, beat_to_sec, tempo_segments
        segs_t = tempo_segments(result)
        off_t = float(result["offset_sec"])
        db_list = []
        b_idx = 0
        while True:
            t_b = off_t + beat_to_sec(segs_t, bar_to_beat(result["meter"], b_idx))
            db_list.append(t_b)
            if t_b >= dur:
                break
            b_idx += 1
        db = np.array(db_list, dtype=float)

    if "sections" in want:
        segs, loud = find_sections(full, db[db <= dur + 1e-6] if len(db) > 1 else db)
        result["sections"] = name_sections(segs, loud)

    if "chords" in want:
        from .timeline import beat_to_sec, tempo_segments
        segs_t = tempo_segments(result)
        off_t = float(result["offset_sec"])
        bt_list, bn_list = [], []
        k_b = 0.0
        while True:
            t_b = off_t + beat_to_sec(segs_t, k_b)
            if t_b >= dur:
                break
            bt_list.append(t_b)
            bn_list.append(k_b)
            k_b += 1.0
        result["chords"] = detect_chords(tonal, np.array(bt_list), np.array(bn_list), key=result.get("key"))
    return result


def waveform_peaks(path: Path, points: int = 1200) -> list[float]:
    import soundfile as sf
    info = sf.info(str(path))
    block = max(1, info.frames // points)
    peaks = []
    for blk in sf.blocks(str(path), blocksize=block, dtype="float32", always_2d=True):
        peaks.append(round(float(np.abs(blk).max()), 3))
    return peaks[:points]


def waveform_envelope(path: Path, points: int = 1600) -> dict:
    """Return dual-layer {'peak': [...], 'rms': [...]} envelope for OLED timeline display."""
    import soundfile as sf
    info = sf.info(str(path))
    block = max(1, info.frames // points)
    peaks, rms_vals = [], []
    for blk in sf.blocks(str(path), blocksize=block, dtype="float32", always_2d=True):
        peaks.append(round(float(np.abs(blk).max()), 3))
        rms_vals.append(round(float(np.sqrt(np.mean(blk * blk))), 3))
    return {"peak": peaks[:points], "rms": rms_vals[:points]}


def stem_loudness(stems: list[dict], stem_dir: Path) -> dict:
    """Compute BS.1770-4 loudness & 4x true-peak diagnostics per stem and for the active mix."""
    import soundfile as sf
    from . import dsp

    per_stem: dict[str, dict] = {}
    mix_sigs = []
    mix_sr = None
    for s in stems:
        p = stem_dir / s["file"]
        if not p.exists():
            continue
        x, sr = sf.read(str(p), dtype="float32", always_2d=True)
        m = dsp.measure_lufs(x, sr)
        m.update(dsp.gain_staging_status(m))
        bands = dsp.spectral_bands(x, sr)
        m["bands"] = bands
        # Flag non-Bass/Drums/Guide stems carrying heavy <80 Hz sub energy
        grp = s.get("group", "Other")
        m["sub_clash"] = bool(grp not in ("Bass", "Drums", "Guide") and bands["sub"] >= 0.14 and m["integrated_lufs"] > -45.0)
        per_stem[s["file"]] = m
        if not s.get("mute") and s.get("group") != "Guide":
            if mix_sr is None:
                mix_sr = sr
            if sr == mix_sr:
                # Normalize to stereo for mix sum
                if x.shape[1] == 1:
                    x = np.repeat(x, 2, axis=1)
                elif x.shape[1] > 2:
                    x = x[:, :2]
                mix_sigs.append(x)

    if mix_sigs and mix_sr:
        max_len = max(a.shape[0] for a in mix_sigs)
        mix = np.zeros((max_len, 2), dtype=np.float64)
        for a in mix_sigs:
            mix[:a.shape[0]] += a
        mix_metrics = dsp.measure_lufs(mix, mix_sr)
    else:
        mix_metrics = dsp.measure_lufs(np.zeros((0, 2), dtype=np.float32), 48000)
    mix_metrics.update(dsp.gain_staging_status(mix_metrics))

    return {"stems": per_stem, "mix": mix_metrics}


def snap_bar1_transient(stems: list[dict], stem_dir: Path, approx_sec: float, window_sec: float = 0.15) -> dict:
    """Lock Bar 1 offset to the exact nearest percussive/rhythmic transient within +/- window_sec.

    Uses high-resolution (hop=64 @ 22.05 kHz -> ~2.9 ms) backtracked onset detection on
    Guide/Drums/Bass stems (falling back to full mix), returning the snapped offset and delta_ms.
    """
    import librosa

    use = [s for s in stems if not s.get("mute") or s.get("group") == "Guide"]
    if not use:
        return {"offset_sec": round(approx_sec, 4), "delta_ms": 0.0, "snapped": False}
    groups = [s.get("group", "Other") for s in use]
    pick = ([i for i, g in enumerate(groups) if g == "Guide"]
            or [i for i, g in enumerate(groups) if g in PERC_GROUPS or g == "Bass"]
            or list(range(len(use))))
    t_lo = max(0.0, float(approx_sec) - window_sec)
    t_hi = float(approx_sec) + window_sec
    sigs = []
    for i in pick:
        p = stem_dir / use[i]["file"]
        if not p.exists():
            continue
        y, _ = librosa.load(str(p), sr=SR, mono=True, offset=t_lo, duration=(t_hi - t_lo) + 0.05)
        if len(y):
            sigs.append(y)
    if not sigs:
        return {"offset_sec": round(approx_sec, 4), "delta_ms": 0.0, "snapped": False}
    n = max(len(s) for s in sigs)
    mix = np.sum([np.pad(s, (0, n - len(s))) for s in sigs], axis=0)
    onsets = librosa.onset.onset_detect(y=mix, sr=SR, hop_length=64, backtrack=True, units="time")
    if not len(onsets):
        return {"offset_sec": round(approx_sec, 4), "delta_ms": 0.0, "snapped": False}
    cand = t_lo + onsets
    best = float(cand[int(np.argmin(np.abs(cand - approx_sec)))])
    delta_ms = round((best - approx_sec) * 1000.0, 2)
    return {"offset_sec": round(best, 4), "delta_ms": delta_ms, "snapped": True}


# ---------------------------------------------------------------------------
# Tempo that follows the drummer
#
# Records cut by live drummers push and pull a few percent, so one BPM drifts away
# from the music (50 to 200 ms over a song). Here every beat is tracked from the
# percussion, each bar gets its own tempo, and bar 0 moves onto the measured downbeat.
# Export then writes one tempo step and one warp marker per bar, so the stems play
# at their own timing and the click, cues and LTC follow them.

TRACK_HOP = 128


def _nearest(onsets: np.ndarray, beats: np.ndarray):
    i = np.clip(np.searchsorted(beats, onsets), 1, len(beats) - 1)
    left = np.abs(onsets - beats[i - 1]) < np.abs(onsets - beats[i])
    idx = np.where(left, i - 1, i)
    return idx, onsets - beats[idx]


def track_beats(onsets: np.ndarray, bpm: float, offset: float, dur: float) -> np.ndarray:
    """Phase-locked beat tracker on onset times: predict the next beat one period on, take the
    hit nearest the prediction within 12% of a beat, pull phase and period toward it, and
    coast where nothing hits. Finds the local tempo; warp_grid() then irons out its slips."""
    p0 = 60.0 / bpm
    p, t = p0, offset
    beats = [t]
    while t + p < dur - 0.05:
        pred = t + p
        j = np.searchsorted(onsets, pred)
        cand = onsets[max(0, j - 2):j + 2]
        cand = cand[np.abs(cand - pred) < 0.12 * p]
        if len(cand):
            err = float(cand[np.argmin(np.abs(cand - pred))] - pred)
            t = pred + 0.6 * err
            p = float(np.clip(p + 0.15 * err, p0 * 0.9, p0 * 1.1))
        else:
            t = pred
        beats.append(t)
    return np.asarray(beats)


def warp_grid(onsets: np.ndarray, bpm: float, offset: float, dur: float, num: int = 4,
              window_bars: int = 4, passes: int = 5, init: np.ndarray | None = None) -> np.ndarray:
    """Beat times that follow the playing. Start from the one-tempo grid (its downbeat is
    already right) and pull it onto the kick and snare: each pass takes the median offset of
    the hits near each beat over a window of bars, smooths it, and moves the grid by it.
    Moves are capped at a sixth of a beat per pass, so the grid can never jump to the "and"
    or to another beat; it follows drift and push and pull at phrase level."""
    per = 60.0 / bpm
    if init is not None:
        g = np.asarray(init, float).copy()
        n = len(g)
    else:
        n = int((dur - offset) / per) + 2
        g = offset + np.arange(n) * per
    half_w = window_bars * num // 2
    for _ in range(passes):
        idx, d = _nearest(onsets, g)
        ok = np.abs(d) < per / 6
        idx, d = idx[ok], d[ok]
        corr = np.full(n, np.nan)
        for k in range(0, n, num):
            m = (idx >= k - half_w) & (idx < k + half_w)
            if m.sum() >= 4:
                corr[k] = np.median(d[m])
        known = np.where(~np.isnan(corr))[0]
        if len(known) < 2:
            break
        corr = np.interp(np.arange(n), known, corr[known])
        # light smoothing so one busy fill cannot bend the grid
        ker = np.ones(num) / num
        corr = np.convolve(np.pad(corr, (num, num), mode="edge"), ker, mode="same")[num:-num]
        g = g + np.clip(corr, -per / 6, per / 6)
        if np.max(np.abs(corr)) < 0.001:
            break
    return g


def grid_error_ms(onsets: np.ndarray, beats: np.ndarray) -> float:
    """Median distance (ms) from each onset near a beat to that beat."""
    if len(beats) < 2 or not len(onsets):
        return 999.0
    _, d = _nearest(onsets, beats)
    per = float(np.median(np.diff(beats)))
    d = d[np.abs(d) < per / 6]
    return float(np.median(np.abs(d)) * 1000.0) if len(d) >= 8 else 999.0


def drift_spread_ms(onsets: np.ndarray, beats: np.ndarray, win: float = 30.0) -> float:
    """How far the grid wanders from the playing: max minus min of the median onset offset in
    30 s windows. A constant offset scores 0; drift or push and pull scores high."""
    if len(beats) < 2 or not len(onsets):
        return 999.0
    _, d = _nearest(onsets, beats)
    per = float(np.median(np.diff(beats)))
    keep = np.abs(d) < per / 6
    t, d = onsets[keep], d[keep]
    if not len(t):
        return 999.0
    meds = [np.median(d[(t >= w) & (t < w + win)]) for w in np.arange(0, t.max(), win)
            if ((t >= w) & (t < w + win)).sum() >= 8]
    return float((max(meds) - min(meds)) * 1000.0) if len(meds) >= 2 else 0.0


def _caught(onsets: np.ndarray, beats: np.ndarray) -> int:
    if len(beats) < 2 or not len(onsets):
        return 0
    _, d = _nearest(onsets, beats)
    return int(np.sum(np.abs(d) < float(np.median(np.diff(beats))) / 6))


def follow_tempo(rhythm: np.ndarray, bpm: float, offset: float, num: int, dur: float,
                 anchor: np.ndarray | None = None) -> dict | None:
    """Per-bar tempo map that follows the recording, or None when one tempo already fits.
    `rhythm` should be the kick and snare (they mark the beat; hats pull toward the "and").
    `anchor` (the kick alone, when split) sets the final phase: the click lands on the kick."""
    import librosa
    on = librosa.onset.onset_detect(y=rhythm, sr=SR, hop_length=TRACK_HOP, backtrack=True, units="time")
    if len(on) < 32:
        return None
    per = 60.0 / bpm
    const = offset + np.arange(int((dur - offset) / per) + 2) * per
    g = warp_grid(on, bpm, offset, dur, num, init=track_beats(on, bpm, offset, dur))
    # bar 1 goes on the real beat nearest the analyzed downbeat (the warp can settle on the
    # beat before it); more than half a beat away means a slip
    i0 = int(np.argmin(np.abs(g[:3] - offset)))
    g = g[i0:]
    if abs(g[0] - offset) > per / 2:
        return None
    half = (g[1:] + g[:-1]) / 2
    if grid_error_ms(on, half) < grid_error_ms(on, g) * 0.8:
        return None  # grid sits on the "and"
    if anchor is not None:  # final phase from the kick alone: the click lands on the kick
        ko = librosa.onset.onset_detect(y=anchor, sr=SR, hop_length=TRACK_HOP, backtrack=True, units="time")
        if len(ko) >= 32:
            _, dk = _nearest(ko, g)
            dk = dk[np.abs(dk) < per / 6]
            if len(dk) >= 16 and abs(float(np.median(dk))) > 0.004:
                g = g + float(np.median(dk))
    before, after = grid_error_ms(on, const), grid_error_ms(on, g)
    drift_const, drift_track = drift_spread_ms(on, const), drift_spread_ms(on, g)
    out = {"error_before_ms": round(before, 1), "drift_const_ms": round(drift_const, 1),
           "drift_track_ms": round(drift_track, 1)}
    # hits caught within a sixth of a beat: a drifting single tempo loses whole stretches of
    # the song (those hits drop out of the drift measure), so compare the catch too
    caught_const, caught_track = _caught(on, const), _caught(on, g)
    out.update({"caught_const": caught_const, "caught_track": caught_track})
    steady = drift_const <= 15.0 or drift_track > drift_const * 0.7
    if steady and caught_const >= 0.9 * caught_track:
        return None  # steady groove: one tempo already follows it
    db = g[::num]
    if len(db) < 3:
        return None
    tm = [{"bar": i, "bpm": round(num * 60.0 / (db[i + 1] - db[i]), 3)} for i in range(len(db) - 1)]
    out.update({"tempo_map": tm, "offset_sec": round(float(db[0]), 4),
                "error_after_ms": round(after, 1), "mode": "follow"})
    return out


def whole_bpm(beat_map: list[dict]) -> int:
    """Nearest whole-number BPM to the song's typical (median) tempo."""
    return int(round(float(np.median([float(t["bpm"]) for t in beat_map]))))


def tempo_map_for_mode(beat_map: list[dict], mode: str) -> list[dict]:
    """What Live plays: the beat map itself (follow) or one whole-number tempo (whole/fixed)."""
    if mode == "follow":
        return [dict(t) for t in beat_map]
    return [{"bar": 0, "bpm": whole_bpm(beat_map)}]


def _beat_stems(stems: list[dict]) -> list[dict]:
    """Kick and snare define the beat; hats, cymbals and percussion play between beats and
    pull a tracker onto the "and". Use kick+snare when split, else the whole Drums group."""
    def nm(s):
        return (s.get("display_name") or s.get("name") or "").lower()
    ks = [s for s in stems if s.get("group") in PERC_GROUPS and any(k in nm(s) for k in ("kick", "snare"))]
    return ks or [s for s in stems if s.get("group") in PERC_GROUPS]


def retrack_song(song: dict, stem_dir: Path) -> dict | None:
    """follow_tempo() for a song already in the library (uses its Drums stems, else Bass)."""
    stems = [s for s in song.get("stems") or [] if not s.get("mute") or s.get("group") == "Drums"]
    use = _beat_stems(stems) or [s for s in stems if s.get("group") == "Bass"]
    if not use:
        return None
    sigs, dur = _load([stem_dir / s["file"] for s in use])
    rhythm = _mix(sigs, list(range(len(sigs))))
    kick = [i for i, s in enumerate(use) if "kick" in (s.get("display_name") or s.get("name") or "").lower()]
    anchor = _mix(sigs, kick) if kick else None
    bpm = float(np.median([t["bpm"] for t in song.get("tempo_map") or [{"bpm": 120}]]))
    num = int((song.get("meter") or [{"num": 4}])[0]["num"])
    return follow_tempo(rhythm, bpm, float(song.get("offset_sec", 0.0)), num, dur, anchor)
