"""Musical time for a song.

Live counts time in quarter-note beats from the start of the arrangement.
A song here has piecewise-constant tempo segments and meter changes, both
keyed by bar number (0-based). Bar 0 is the downbeat of the song proper;
count-in bars are added in front at export time.
"""
from __future__ import annotations

from dataclasses import dataclass


def meter_at(meter: list[dict], bar: int) -> tuple[int, int]:
    num, den = 4, 4
    for m in sorted(meter or [], key=lambda m: m["bar"]):
        if m["bar"] <= bar:
            num, den = int(m["num"]), int(m["den"])
    return num, den


def quarters_per_bar(num: int, den: int) -> float:
    return num * 4.0 / den


def bar_to_beat(meter: list[dict], bar: float) -> float:
    """Quarter-note beat at the start of (possibly fractional) bar."""
    beat = 0.0
    whole = int(bar)
    for b in range(whole):
        beat += quarters_per_bar(*meter_at(meter, b))
    beat += (bar - whole) * quarters_per_bar(*meter_at(meter, whole))
    return beat


def beat_to_bar(meter: list[dict], beat: float) -> float:
    bar = 0
    acc = 0.0
    while True:
        q = quarters_per_bar(*meter_at(meter, bar))
        if acc + q > beat + 1e-9:
            return bar + (beat - acc) / q
        acc += q
        bar += 1
        if bar > 100000:
            raise ValueError("beat out of range")


@dataclass
class TempoSeg:
    beat: float  # start beat (quarters)
    bpm: float


def tempo_segments(song: dict) -> list[TempoSeg]:
    meter = song.get("meter") or []
    segs = [TempoSeg(bar_to_beat(meter, t["bar"]), float(t["bpm"]))
            for t in sorted(song.get("tempo_map") or [{"bar": 0, "bpm": 120}], key=lambda t: t["bar"])]
    if segs[0].beat > 0:
        segs.insert(0, TempoSeg(0.0, segs[0].bpm))
    return segs


def beat_to_sec(segs: list[TempoSeg], beat: float) -> float:
    """Seconds from bar 0 to `beat`. Negative beats use the first tempo."""
    if beat <= 0:
        return beat * 60.0 / segs[0].bpm
    t = 0.0
    for i, s in enumerate(segs):
        end = segs[i + 1].beat if i + 1 < len(segs) else float("inf")
        if beat <= end:
            return t + (beat - s.beat) * 60.0 / s.bpm
        t += (end - s.beat) * 60.0 / s.bpm
    return t


def sec_to_beat(segs: list[TempoSeg], sec: float) -> float:
    if sec <= 0:
        return sec * segs[0].bpm / 60.0
    t = 0.0
    for i, s in enumerate(segs):
        end = segs[i + 1].beat if i + 1 < len(segs) else float("inf")
        dur = (end - s.beat) * 60.0 / s.bpm
        if sec <= t + dur:
            return s.beat + (sec - t) * s.bpm / 60.0
        t += dur
    return segs[-1].beat


def song_length_beats(song: dict) -> float:
    segs = tempo_segments(song)
    audio_end = song.get("duration_sec", 0) - song.get("offset_sec", 0)
    b = sec_to_beat(segs, max(audio_end, 0))
    secs = song.get("sections") or []
    if secs:
        last = max(s["start_bar"] + s["bars"] for s in secs)
        b = max(b, bar_to_beat(song.get("meter") or [], last))
    return b


def song_length_bars(song: dict) -> int:
    import math
    return int(math.ceil(beat_to_bar(song.get("meter") or [], song_length_beats(song)) - 1e-6))
