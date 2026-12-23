"""Render the generated audio for a song: click, spoken cues, LTC.

Every render covers the song from the start of the count-in to the end,
so in Ableton each one is a single clip that starts with the song.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from math import gcd
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from . import dsp
from . import ltc as ltcmod
from .timeline import (bar_to_beat, beat_to_sec, meter_at, quarters_per_bar,
                       song_length_bars, tempo_segments)

CACHE = Path(tempfile.gettempdir()) / "stagebuilder-tts"


def count_in_bars(song: dict, settings: dict) -> int:
    c = song.get("count_in_bars")
    ci = int(settings.get("count_in_bars", 1) if c is None else c)
    # Ensure count-in always covers offset_sec so the top of a song is never clipped on export.
    off = float(song.get("offset_sec", 0.0) or 0.0)
    if off > 0.0 and ci > 0:
        meter = song.get("meter") or []
        wtm = song.get("warp_tempo_map") or []
        bpm = float(wtm[0]["bpm"]) if wtm else float((song.get("tempo_map") or [{"bpm": 120.0}])[0]["bpm"])
        bar_sec = quarters_per_bar(*meter_at(meter, 0)) * 60.0 / max(bpm, 1.0)
        needed = int(np.ceil((off - 1e-4) / bar_sec))
        if needed > ci:
            ci = needed
    return ci


def _tick(sr, accent: bool, sound: str, subdiv: bool = False, pitch_st: float = 0.0) -> np.ndarray:
    return dsp.synth_click(sr, accent, sound, subdiv=subdiv, pitch_st=pitch_st)


def song_grid(song: dict, settings: dict):
    """Yield (seconds_from_render_start, bar_index, beat_in_bar, is_downbeat) for every click."""
    meter = song.get("meter") or []
    segs = tempo_segments(song)
    ci = count_in_bars(song, settings)
    mult = float(song.get("click_mult") or 1.0)
    num0, den0 = meter_at(meter, 0)
    ci_beats = ci * quarters_per_bar(num0, den0)
    t0 = beat_to_sec(segs, -ci_beats)  # negative
    bars = song_length_bars(song)
    for bar in range(-ci, bars):
        num, den = meter_at(meter, max(bar, 0))
        step = 4.0 / den / mult
        start = bar * quarters_per_bar(num, den) if bar < 0 else bar_to_beat(meter, bar)
        n = int(round(quarters_per_bar(num, den) / step))
        for k in range(n):
            beat = start + k * step
            yield beat_to_sec(segs, beat) - t0, bar, k, k == 0


def render_length_sec(song: dict, settings: dict) -> float:
    meter = song.get("meter") or []
    segs = tempo_segments(song)
    ci = count_in_bars(song, settings)
    ci_beats = ci * quarters_per_bar(*meter_at(meter, 0))
    end_beat = bar_to_beat(meter, song_length_bars(song))
    return beat_to_sec(segs, end_beat) - beat_to_sec(segs, -ci_beats)


def render_click(song: dict, settings: dict, sr: int) -> np.ndarray:
    total = int(np.ceil(render_length_sec(song, settings) * sr)) + sr
    out = np.zeros(total, dtype=np.float32)
    sound = settings.get("click_sound", "wood")
    pitch_st = float(settings.get("click_pitch", 0.0) or 0.0)
    mult = float(song.get("click_mult") or 1.0)
    sub_stride = int(round(mult)) if mult > 1.0 else 1
    acc = _tick(sr, True, sound, subdiv=False, pitch_st=pitch_st)
    norm = _tick(sr, False, sound, subdiv=False, pitch_st=pitch_st)
    sub = _tick(sr, False, sound, subdiv=True, pitch_st=pitch_st) if sub_stride > 1 else norm
    for t, bar, k, down in song_grid(song, settings):
        if down:
            tk = acc
        elif sub_stride > 1 and (k % sub_stride) != 0:
            tk = sub
        else:
            tk = norm
        dsp.place_click(out, t * sr, tk)
    return dsp.limit_true_peak(out, sr, ceiling_db=-1.0)


# ---------------- speech ----------------

def _resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    g = gcd(sr_in, sr_out)
    return resample_poly(x, sr_out // g, sr_in // g).astype(np.float32)


def speak(text: str, sr: int, voice: str = "Samantha") -> np.ndarray:
    """Text to speech. macOS `say` on the Mac; espeak-ng or a tone as fallback."""
    CACHE.mkdir(exist_ok=True)
    key = hashlib.sha1(f"v2|{voice}|{text}|{sr}".encode()).hexdigest()[:16]
    cached = CACHE / f"{key}.wav"
    if cached.exists():
        x, _ = sf.read(cached, dtype="float32")
        return x
    tmp = CACHE / f"{key}.tmp.aiff"
    x = None
    if sys.platform == "darwin" and shutil.which("say"):
        # plain AIFF output (big-endian 16-bit); asking `say` for little-endian float in AIFF fails
        for cmd in (["say", "-v", voice, "-o", str(tmp), text], ["say", "-o", str(tmp), text]):
            if subprocess.run(cmd, capture_output=True).returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                x, sr_in = sf.read(tmp, dtype="float32")
                break
    if x is None and (shutil.which("espeak-ng") or shutil.which("espeak")):
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        wav = tmp.with_suffix(".wav")
        subprocess.run([exe, "-w", str(wav), text], check=True, capture_output=True)
        x, sr_in = sf.read(wav, dtype="float32")
        wav.unlink(missing_ok=True)
    if x is None:  # no speech engine: two short tones so timing is still audible
        sr_in = sr
        t = np.arange(int(sr * 0.12)) / sr
        tone = np.sin(2 * np.pi * 880 * t) * np.hanning(len(t))
        x = np.concatenate([tone, np.zeros(int(sr * 0.05)), tone]).astype(np.float32)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = _resample(x, sr_in, sr)
    x = dsp.process_cue_voice(x, sr, target_lufs=-16.0)
    tmp.unlink(missing_ok=True)
    sf.write(cached, x, sr)
    return x


COUNT_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]


def cue_events(song: dict, settings: dict) -> list[tuple[float, str]]:
    """(seconds from render start, phrase) for every spoken cue."""
    meter = song.get("meter") or []
    segs = tempo_segments(song)
    ci = count_in_bars(song, settings)
    ci_beats = ci * quarters_per_bar(*meter_at(meter, 0))
    t0 = beat_to_sec(segs, -ci_beats)
    lead = float(settings.get("cue_lead_beats", 4))
    ev = []
    # count-in: song name on the first beat when there are 2+ bars, then counts on the last bar
    if ci > 0:
        num, den = meter_at(meter, 0)
        last_bar_start = -quarters_per_bar(num, den)
        if ci >= 2:
            ev.append((0.0, song.get("title", "")))
        for k in range(num):
            beat = last_bar_start + k * 4.0 / den
            ev.append((beat_to_sec(segs, beat) - t0, COUNT_WORDS[k % len(COUNT_WORDS)]))
    for s in song.get("sections") or []:
        if s.get("cue", True) is False or s["start_bar"] == 0 and ci > 0:
            continue
        beat = bar_to_beat(meter, s["start_bar"]) - lead
        phrase = s.get("cue_text") or s["name"]
        if s.get("loop") and "loop" not in phrase.lower():
            phrase = f"{phrase}, loop"
        ev.append((beat_to_sec(segs, beat) - t0, phrase))
    return sorted(ev)


def render_cues(song: dict, settings: dict, sr: int) -> np.ndarray:
    total = int(np.ceil(render_length_sec(song, settings) * sr)) + sr * 2
    out = np.zeros(total, dtype=np.float32)
    voice = settings.get("cue_voice", "Samantha")
    fade_n = max(8, int(round(0.012 * sr)))
    for t, text in cue_events(song, settings):
        if not text:
            continue
        x = speak(text, sr, voice)
        i = max(0, int(round(t * sr)))
        j = min(total, i + len(x))
        if j <= i:
            continue
        # Smoothly duck any still-ringing previous cue tail so overlapping cues stay clear
        if np.any(out[i:j] != 0.0):
            duck = np.full(j - i, 0.25, dtype=np.float32)
            fn = min(fade_n, len(duck))
            duck[:fn] = np.linspace(1.0, 0.25, fn, dtype=np.float32)
            out[i:j] *= duck
        out[i:j] += x[: j - i]
    return dsp.limit_true_peak(out, sr, ceiling_db=-1.0)


def render_ltc(song: dict, settings: dict, sr: int, start_tc) -> np.ndarray:
    return ltcmod.encode(start_tc, render_length_sec(song, settings) + 0.5, settings.get("ltc_fps", 30), sr)


def song_start_tc(song: dict, settings: dict, index: int = 0):
    if song.get("ltc_start"):
        return ltcmod.parse_tc(song["ltc_start"])
    h = int(settings.get("ltc_start_hour", 1)) + (index if settings.get("ltc_per_song", True) else 0)
    return (h % 24, 0, 0, 0)


def render_all(song: dict, settings: dict, out_dir: Path, index: int = 0, roles=("CLICK", "CUES", "LTC")) -> dict:
    """Write CLICK, CUES and LTC wavs. Returns {role: path}."""
    sr = int(settings.get("sample_rate", 48000))
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for role, fn in (("CLICK", lambda: render_click(song, settings, sr)),
                     ("CUES", lambda: render_cues(song, settings, sr)),
                     ("LTC", lambda: render_ltc(song, settings, sr, song_start_tc(song, settings, index)))):
        if role not in roles:
            continue
        p = out_dir / f"{role}.wav"
        sf.write(p, fn(), sr, subtype="PCM_24")
        files[role] = p
    return files


def standalone_ltc(path: Path, start: str, seconds: float, fps, sr: int = 48000):
    sf.write(path, ltcmod.encode(ltcmod.parse_tc(start), seconds, fps, sr), sr, subtype="PCM_24")


def standalone_cue(path: Path, text: str, sr: int = 48000, voice: str = "Samantha"):
    sf.write(path, speak(text, sr, voice), sr, subtype="PCM_24")
