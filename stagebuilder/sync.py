"""Follow Live's transport and fan it out.

Live is set to send MIDI Clock (with Song Position Pointer) to a virtual port
(IAC Driver Bus 1 by default). From that we know the arrangement beat; with the
set map written at export time we know the song, section, bar and timecode.

Outputs:
  * state for the charts pages (pushed over WebSocket by the server)
  * MIDI Timecode (quarter frames, plus a full frame on every locate) to any
    MIDI port, including a macOS Network MIDI session for lighting and video desks
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path

from . import ltc as ltcmod
from .timeline import TempoSeg, beat_to_bar, beat_to_sec, meter_at, quarters_per_bar


class SetMap:
    """What the exporter placed where. Written as <set>.setmap.json next to the .als."""

    def __init__(self, data: dict):
        self.data = data
        self.songs = data["songs"]
        self.tempo = [TempoSeg(e["beat"], e["bpm"]) for e in data["tempo"]]

    @classmethod
    def load(cls, path: Path):
        return cls(json.loads(Path(path).read_text()))

    def arrangement_sec(self, beat: float) -> float:
        return beat_to_sec(self.tempo, beat)

    def locate(self, beat: float) -> dict:
        song = None
        for s in self.songs:
            if s["pos"] - 1e-6 <= beat:
                song = s
        if song is None:
            return {"song_id": None}
        meter = song["meter"]
        rel = beat - song["bar0"]
        bar = beat_to_bar(meter, rel) if rel >= 0 else rel / quarters_per_bar(*meter_at(meter, 0))
        section = None
        for sec in song["sections"]:
            if sec["start_bar"] <= bar + 1e-6:
                section = sec
        num, den = meter_at(meter, max(int(bar), 0))
        beat_in_bar = (bar - int(bar)) * num if bar >= 0 else (bar % 1) * num
        sec_from_song = self.arrangement_sec(beat) - self.arrangement_sec(song["pos"])
        return {"song_id": song["id"], "title": song["title"], "index": song["index"], "bar": bar,
                "beat_in_bar": beat_in_bar, "section": section["name"] if section else None,
                "section_index": song["sections"].index(section) if section else -1,
                "sec_from_song": sec_from_song, "ltc_start": song["ltc_start"], "fps": self.data["fps"]}


def write_setmap(path: Path, lib, song_ids: list[str], settings: dict):
    """Mirror the exporter's placement math so the sync engine knows the layout."""
    from . import render
    from .timeline import bar_to_beat, song_length_bars, tempo_segments
    out = {"fps": settings.get("ltc_fps", 30), "songs": [], "tempo": []}
    pos = 0.0
    gap = int(settings.get("gap_bars", 2))
    for i, sid in enumerate(song_ids):
        s = lib.song(sid)
        meter = s.get("meter") or [{"bar": 0, "num": 4, "den": 4}]
        segs = tempo_segments(s)
        qpb = quarters_per_bar(*meter_at(meter, 0))
        ci = render.count_in_bars(s, settings)
        bar0 = pos + ci * qpb
        total = ci * qpb + bar_to_beat(meter, song_length_bars(s))
        tc = render.song_start_tc(s, settings, i)
        out["songs"].append({"id": sid, "title": s["title"], "index": i, "pos": pos, "bar0": bar0, "end": pos + total,
                             "meter": meter, "sections": s.get("sections") or [], "ltc_start": list(tc)})
        out["tempo"].append({"beat": pos, "bpm": segs[0].bpm})
        for seg in segs[1:]:
            out["tempo"].append({"beat": bar0 + seg.beat, "bpm": seg.bpm})
        pos += total + gap * qpb
    Path(path).write_text(json.dumps(out, indent=1))
    return out


class Transport:
    """Parses MIDI clock/SPP/start/stop into a beat position. Feed it raw status bytes."""

    def __init__(self):
        self.playing = False
        self.ticks = 0          # clocks since the last SPP
        self.spp_beats = 0.0    # beat at the last SPP
        self.last_tick = None
        self.tick_times = deque(maxlen=48)
        self.listeners = []

    @property
    def beat(self) -> float:
        b = self.spp_beats + self.ticks / 24.0
        if self.playing and self.last_tick and len(self.tick_times) > 4:
            # interpolate between clocks
            per = (self.tick_times[-1] - self.tick_times[0]) / (len(self.tick_times) - 1)
            if per > 0:
                b += min(1.0, (time.monotonic() - self.last_tick) / per) / 24.0
        return b

    @property
    def bpm(self) -> float | None:
        if len(self.tick_times) < 8:
            return None
        per = (self.tick_times[-1] - self.tick_times[0]) / (len(self.tick_times) - 1)
        return 60.0 / (per * 24) if per > 0 else None

    def feed(self, msg_bytes, now: float | None = None):
        now = time.monotonic() if now is None else now
        st = msg_bytes[0]
        if st == 0xF8:
            if self.playing:
                self.ticks += 1
                self.last_tick = now
                self.tick_times.append(now)
        elif st == 0xF2 and len(msg_bytes) >= 3:
            self.spp_beats = (msg_bytes[1] | (msg_bytes[2] << 7)) / 4.0
            self.ticks = 0
            self.tick_times.clear()
            self._emit("locate")
        elif st == 0xFA:
            self.spp_beats, self.ticks = 0.0, 0
            self.playing = True
            self.tick_times.clear()
            self._emit("start")
        elif st == 0xFB:
            self.playing = True
            self.tick_times.clear()
            self._emit("start")
        elif st == 0xFC:
            self.playing = False
            self._emit("stop")

    def _emit(self, ev):
        for fn in self.listeners:
            try:
                fn(ev)
            except Exception:
                pass


def mtc_full_frame(tc, fps) -> list[int]:
    h, m, s, f = tc
    rate = {24: 0, 25: 1, "29.97df": 2, 30: 3}.get(fps if fps != 29.97 else "29.97df", 3)
    return [0xF0, 0x7F, 0x7F, 0x01, 0x01, (rate << 5) | h, m, s, f, 0xF7]


def mtc_quarter_frames(tc, fps) -> list[list[int]]:
    """The 8 quarter-frame messages that describe `tc` (sent over 2 frames)."""
    h, m, s, f = tc
    rate = {24: 0, 25: 1, "29.97df": 2, 30: 3}.get(fps if fps != 29.97 else "29.97df", 3)
    vals = [f & 0xF, f >> 4, s & 0xF, s >> 4, m & 0xF, m >> 4, h & 0xF, (h >> 4) | (rate << 1)]
    return [[0xF1, (i << 4) | v] for i, v in enumerate(vals)]


class Engine:
    """Ties transport, set map, MTC output and state listeners together."""

    def __init__(self, settings: dict):
        self.settings = settings
        self.transport = Transport()
        self.setmap: SetMap | None = None
        self.state_listeners = []
        self.mtc_out = None
        self.in_port = None
        self.monitor = deque(maxlen=200)
        self._stop = threading.Event()
        self.transport.listeners.append(self._on_transport)
        self._qf_index = 0
        self.manual = None  # charts can be driven by hand when Live isn't sending clock

    def load_setmap(self, path: Path):
        self.setmap = SetMap.load(path)

    def state(self) -> dict:
        if self.manual is not None:
            return dict(self.manual, playing=False, source="manual")
        st = {"playing": self.transport.playing, "beat": self.transport.beat, "bpm": self.transport.bpm, "source": "clock"}
        if self.setmap:
            st.update(self.setmap.locate(self.transport.beat))
        return st

    def timecode(self):
        if not self.setmap:
            return None
        loc = self.setmap.locate(self.transport.beat)
        if not loc.get("song_id"):
            return None
        fps = loc["fps"]
        real, _, _ = ltcmod.fps_info(fps)
        start = ltcmod.tc_to_frames(*loc["ltc_start"], fps)
        return ltcmod.frames_to_tc(start + int(loc["sec_from_song"] * real), fps)

    def _on_transport(self, ev):
        if ev in ("locate", "start") and self.mtc_out is not None:
            tc = self.timecode()
            if tc:
                self.mtc_out.send_raw(mtc_full_frame(tc, self.settings.get("ltc_fps", 30)))
        self._push()

    def _push(self):
        s = self.state()
        for fn in list(self.state_listeners):
            try:
                fn(s)
            except Exception:
                pass

    # ---------- MIDI I/O (python-rtmidi via mido) ----------
    def open_ports(self):
        """Never raises: a missing MIDI backend or port leaves the rest of the app running."""
        try:
            return self._open_ports()
        except Exception as e:
            threading.Thread(target=self._loop, daemon=True).start()
            return f"MIDI unavailable ({e.__class__.__name__}: {e}). Install python-rtmidi and check Audio MIDI Setup."

    def _open_ports(self):
        import mido
        msgs = []
        name = self.settings.get("midi_clock_port") or ""
        ins = mido.get_input_names()
        match = next((n for n in ins if name and name.lower() in n.lower()), None)
        if match:
            self.in_port = mido.open_input(match, callback=self._midi_in)
            msgs.append(f"listening for clock on {match}")
        else:
            msgs.append(f"clock port '{name}' not found; inputs: {ins}")
        out = self.settings.get("mtc_out_port") or ""
        outs = mido.get_output_names()
        omatch = next((n for n in outs if out and out.lower() in n.lower()), None)
        if omatch:
            port = mido.open_output(omatch)

            class Raw:
                def send_raw(_, data):
                    port.send(mido.Message.from_bytes(data))
            self.mtc_out = Raw()
            msgs.append(f"sending MTC to {omatch}")
        threading.Thread(target=self._loop, daemon=True).start()
        return "; ".join(msgs)

    def _midi_in(self, msg):
        data = msg.bytes()
        if data[0] != 0xF8:
            self.monitor.append((time.time(), msg.hex()))
        self.transport.feed(data)

    def _loop(self):
        last_push = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if self.transport.playing and self.mtc_out is not None:
                tc = self.timecode()
                if tc:
                    fps = self.settings.get("ltc_fps", 30)
                    if self._qf_index == 0:
                        self._qf = mtc_quarter_frames(tc, fps)
                    self.mtc_out.send_raw(self._qf[self._qf_index])
                    self._qf_index = (self._qf_index + 1) % 8
                    real, _, _ = ltcmod.fps_info(fps)
                    time.sleep(max(0.0, 1.0 / (real * 4) - (time.monotonic() - now)))
                    if time.monotonic() - last_push > 0.1:
                        self._push()
                        last_push = time.monotonic()
                    continue
            if time.monotonic() - last_push > 0.1 and self.transport.playing:
                self._push()
                last_push = time.monotonic()
            time.sleep(0.005)

    def close(self):
        self._stop.set()
