"""Build a synthetic multitrack song with known tempo, key, sections and chords."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100
NOTE = {"C": 0, "Db": 1, "D": 2, "Eb": 3, "E": 4, "F": 5, "Gb": 6, "G": 7, "Ab": 8, "A": 9, "Bb": 10, "B": 11}


def midi_hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def chord_notes(name):
    minor = name.endswith("m")
    root = NOTE[name[:-1] if minor else name]
    return [root, root + (3 if minor else 4), root + 7]


# Eb major. Intro 4 bars, Verse 8, Chorus 8, Verse 8, Chorus 8, Outro 4
FORM = [
    ("Intro", 4, ["Eb", "Ab"], 0.35, False),
    ("Verse", 8, ["Eb", "Cm", "Ab", "Bb"], 0.6, True),
    ("Chorus", 8, ["Ab", "Bb", "Gm", "Cm"], 1.0, True),
    ("Verse", 8, ["Eb", "Cm", "Ab", "Bb"], 0.6, True),
    ("Chorus", 8, ["Ab", "Bb", "Gm", "Cm"], 1.0, True),
    ("Outro", 4, ["Eb", "Ab"], 0.35, False),
]


def build(out_dir: Path, bpm=92.0, lead_silence=1.3, pickup=True):
    out_dir.mkdir(parents=True, exist_ok=True)
    beat = 60.0 / bpm
    bars = sum(f[1] for f in FORM)
    total = int((lead_silence + (bars + 2) * 4 * beat) * SR)
    drums, bass, keys = (np.zeros(total, np.float32) for _ in range(3))
    rng = np.random.default_rng(1)
    t0 = lead_silence
    bar = 0
    truth = {"bpm": bpm, "offset": t0, "sections": [], "key": "Eb", "chords": []}

    def add(buf, start, sig):
        i = int(start * SR)
        j = min(len(buf), i + len(sig))
        if 0 <= i < len(buf):
            buf[i:j] += sig[: j - i]

    kick_t = np.arange(int(0.25 * SR)) / SR
    kick = (np.sin(2 * np.pi * (50 + 90 * np.exp(-kick_t * 30)) * kick_t) * np.exp(-kick_t * 12)).astype(np.float32)
    snare = (rng.standard_normal(int(0.18 * SR)) * np.exp(-np.arange(int(0.18 * SR)) / SR * 22)).astype(np.float32) * 0.5
    hat = (rng.standard_normal(int(0.04 * SR)) * np.exp(-np.arange(int(0.04 * SR)) / SR * 120)).astype(np.float32) * 0.15

    if pickup:  # one-beat keys pickup before bar 0
        n = chord_notes("Bb")
        tt = np.arange(int(beat * SR)) / SR
        add(keys, t0 - beat, sum(np.sin(2 * np.pi * midi_hz(60 + x) * tt) for x in n).astype(np.float32) * 0.1)

    for name, nbars, prog, level, has_drums in FORM:
        truth["sections"].append({"name": name, "start_bar": bar, "bars": nbars})
        for b in range(nbars):
            start = t0 + (bar + b) * 4 * beat
            ch = prog[(b // max(1, nbars // len(prog))) % len(prog)] if nbars >= len(prog) else prog[b % len(prog)]
            if not truth["chords"] or truth["chords"][-1]["chord"] != ch:
                truth["chords"].append({"beat": (bar + b) * 4.0, "chord": ch})
            notes = chord_notes(ch)
            tt = np.arange(int(4 * beat * SR)) / SR
            env = np.minimum(1, tt * 20) * np.exp(-tt * 0.4)
            pad = sum(np.sin(2 * np.pi * midi_hz(60 + n) * tt) + 0.3 * np.sin(2 * np.pi * 2 * midi_hz(60 + n) * tt) for n in notes)
            add(keys, start, (pad * env * 0.12 * level).astype(np.float32))
            for q in range(4):
                bt = start + q * beat
                bl = np.arange(int(beat * 0.9 * SR)) / SR
                add(bass, bt, (np.sin(2 * np.pi * midi_hz(36 + notes[0]) * bl) * np.exp(-bl * 3) * 0.5 * level).astype(np.float32))
                if has_drums:
                    if q in (0, 2):
                        add(drums, bt, kick * level)
                    if q in (1, 3):
                        add(drums, bt, snare * level)
                    add(drums, bt, hat * level)
                    add(drums, bt + beat / 2, hat * level)
        bar += nbars
    for name, buf in (("Drums", drums), ("Bass", bass), ("Keys Pad", keys)):
        sf.write(out_dir / f"{name}.wav", np.stack([buf, buf], axis=1) * 0.8, SR, subtype="PCM_24")
    truth["bars"] = bar
    truth["duration"] = total / SR
    return truth
