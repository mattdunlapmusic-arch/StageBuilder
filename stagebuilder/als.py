"""Ableton Live set export and re-import.

Export works by cloning prototype tracks and clips out of a template set,
so the XML Live sees is always XML Live itself wrote. Template lookup order:
  1. templates/user_template.als  (a set saved by your own Live; recommended)
  2. templates/live12_base.als     (empty Live 12.4 set) with live12_clips.xml
  3. templates/proto_audio.als + templates/proto_midi.als  (Live 10.1 sets, last resort)

In a user template, a track whose name matches a role is used as that role's
prototype, so routing, colors, devices and sends you set once carry into every
export. Roles: CLICK, CUES, LTC, REF, SONG, SECTIONS, LYRICS, a stem group name
(Drums, Bass, Keys...), or a preset device name (Rev2, Jupiter-80...).
"""
from __future__ import annotations

import copy
import re
import gzip
import json
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import soundfile as sf

from . import render
from .timeline import bar_to_beat, meter_at, quarters_per_bar, sec_to_beat, song_length_bars, tempo_segments

TEMPLATES = Path(__file__).parent / "templates"
FIRST_EVENT = "-63072000"
WARP_MODES = {"beats": 0, "tones": 1, "texture": 2, "repitch": 3, "complex": 4, "complexpro": 6}


def read_als(path: Path) -> ET.ElementTree:
    with gzip.open(path, "rb") as f:
        return ET.ElementTree(ET.fromstring(f.read()))


def write_als(tree: ET.ElementTree, path: Path):
    data = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(tree.getroot(), encoding="utf-8")
    with gzip.open(path, "wb", compresslevel=6) as f:
        f.write(data)


def _v(el: ET.Element, path: str, value=None):
    """Get or set the Value attribute of a child element."""
    node = el.find(path)
    if node is None:
        raise KeyError(path)
    if value is None:
        return node.get("Value")
    node.set("Value", str(value))
    return node


def _color(el: ET.Element, value):
    """Live 10 uses ColorIndex, Live 11+ uses Color (same palette index)."""
    node = el.find("Color")
    if node is None:
        node = el.find("ColorIndex")
    if node is not None:
        node.set("Value", str(value))


def _setv(el: ET.Element, path: str, value):
    node = el.find(path)
    if node is not None:
        node.set("Value", str(value))


def main_track(ls: ET.Element) -> ET.Element:
    m = ls.find("MainTrack")
    return m if m is not None else ls.find("MasterTrack")


def _fmt(x: float) -> str:
    s = f"{x:.10f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def time_sig_enum(num: int, den: int) -> int:
    import math
    return (num - 1) + 99 * int(round(math.log2(den)))


class Builder:
    def __init__(self, settings: dict, template: Path | None = None):
        self.settings = settings
        user = template or (TEMPLATES / "user_template.als")
        if template is None and os.environ.get("SB_NO_USER_TEMPLATE"):  # tests: stock template only
            user = TEMPLATES / "live12_base.als"
        if not user.exists():
            user = TEMPLATES / "live12_base.als"
        if user.exists():
            base = read_als(user)
            midi_src = base
        else:
            base = read_als(TEMPLATES / "proto_audio.als")
            midi_src = read_als(TEMPLATES / "proto_midi.als")
        self.tree = base
        self.ls = base.getroot().find("LiveSet")
        self.next_id = int(_v(self.ls, "NextPointeeId"))
        tracks = self.ls.find("Tracks")
        self.role_protos: dict[str, ET.Element] = {}
        audio_proto = midi_proto = group_proto = None
        # carried tracks (STUTTER, STUTTER MIDI...) ride along as they are; they must never be the
        # pattern for other tracks, or every stem would get Stutter Edit and every MIDI track the pad controller
        carry = {str(n).upper() for n in (settings.get("carry_tracks") or [])}
        for t in list(tracks):
            name = self._track_name(t)
            if t.tag in ("AudioTrack", "MidiTrack", "GroupTrack") and name:
                self.role_protos.setdefault(name.upper(), t)
            if t.tag == "AudioTrack" and audio_proto is None and name.upper() not in carry:
                audio_proto = t
            if t.tag == "MidiTrack" and midi_proto is None and midi_src is base and name.upper() not in carry:
                midi_proto = t
            if t.tag == "GroupTrack" and group_proto is None:
                group_proto = t
            if t.tag in ("AudioTrack", "MidiTrack", "GroupTrack"):
                tracks.remove(t)
        if midi_proto is None:
            # no plain MIDI track in the template: use a matching Live-version stock MIDI track
            fallback = TEMPLATES / "live12_base.als" if base.getroot().find("LiveSet/MainTrack") is not None else TEMPLATES / "proto_midi.als"
            midi_src = read_als(fallback)
            midi_proto = next(t for t in midi_src.getroot().find("LiveSet/Tracks") if t.tag == "MidiTrack")
        if audio_proto is None or midi_proto is None:
            raise RuntimeError("template needs at least one audio track and one MIDI track")
        # clip prototypes must match the set's Live version
        if base.getroot().find("LiveSet/MainTrack") is not None:
            clip_src = ET.fromstring((TEMPLATES / "live12_clips.xml").read_text())
        else:
            clip_src = read_als(TEMPLATES / "proto_audio.als").getroot()
            clip_src.append(next(read_als(TEMPLATES / "proto_midi.als").getroot().iter("MidiClip")))
        self.audio_clip_proto = copy.deepcopy(next(audio_proto.iter("AudioClip"), None) or next(clip_src.iter("AudioClip")))
        self.midi_clip_proto = copy.deepcopy(next(midi_proto.iter("MidiClip"), None) or next(clip_src.iter("MidiClip")))
        self.audio_proto = self._clean(copy.deepcopy(audio_proto))
        self.midi_proto = self._clean(copy.deepcopy(midi_proto), strip_devices=midi_src is not base)
        if midi_src is not base:  # the MIDI prototype came from another set: give it this set's sends
            self._copy_sends(self.audio_proto, self.midi_proto)
        self.group_proto = self._clean(copy.deepcopy(group_proto)) if group_proto is not None else None
        self.role_protos = {k: self._clean(copy.deepcopy(v), strip_devices=False) for k, v in self.role_protos.items()}
        self.tracks = tracks
        self.track_id = 1000
        self.master = main_track(self.ls)
        self.live12 = self.ls.find("MainTrack") is not None
        self.locators: list[tuple[float, str]] = []
        self.abs_root: Path | None = None  # project folder as the Mac sees it, when exporting from elsewhere
        self.tempo_events: list[tuple[float, float]] = []
        self.meter_events: list[tuple[float, int]] = []

    # ---------- helpers ----------
    @staticmethod
    def _track_name(t):
        n = t.find("Name/UserName")
        e = t.find("Name/EffectiveName")
        return (n.get("Value") if n is not None and n.get("Value") else (e.get("Value") if e is not None else "")) or ""

    @staticmethod
    def _clean(t: ET.Element, strip_devices=True) -> ET.Element:
        for seq in ("DeviceChain/MainSequencer", "DeviceChain/FreezeSequencer"):
            s = t.find(seq)
            if s is None:
                continue
            for ev in s.iter("Events"):
                for c in list(ev):
                    if c.tag in ("AudioClip", "MidiClip"):
                        ev.remove(c)
            for slot in s.iter("ClipSlot"):
                inner = slot.find("ClipSlot")
                if inner is not None:
                    for v in inner:
                        for c in list(v):
                            v.remove(c)
        if strip_devices:
            inner_chain = t.find("DeviceChain/DeviceChain/Devices")
            if inner_chain is not None:
                for c in list(inner_chain):
                    inner_chain.remove(c)
        env = t.find("AutomationEnvelopes/Envelopes")
        if env is not None:
            for c in list(env):
                env.remove(c)
        rec = t.find("DeviceChain/MainSequencer/Recorder/IsArmed")
        if rec is not None:
            rec.set("Value", "false")
        return t

    def _copy_sends(self, src: ET.Element, dst: ET.Element):
        s = src.find("DeviceChain/Mixer/Sends")
        d = dst.find("DeviceChain/Mixer/Sends")
        if s is None or d is None:
            return
        for c in list(d):
            d.remove(c)
        for c in s:
            d.append(copy.deepcopy(c))

    def _renumber(self, el: ET.Element):
        """Give every automation/modulation pointee a fresh id, as Live does for new tracks."""
        for node in el.iter():
            if "Id" in node.attrib and (node.find("LockEnvelope") is not None or node.tag == "Pointee"):
                node.set("Id", str(self.next_id))
                self.next_id += 1

    def _new_track(self, kind: str, name: str, color: int, role: str | None = None) -> ET.Element:
        proto = self.role_protos.get((role or name).upper())
        if proto is None or proto.tag != {"audio": "AudioTrack", "midi": "MidiTrack", "group": "GroupTrack"}[kind]:
            proto = {"audio": self.audio_proto, "midi": self.midi_proto, "group": self.group_proto}[kind]
            use_color = True
        else:
            use_color = False
        t = copy.deepcopy(proto)
        self._renumber(t)
        t.set("Id", str(self.track_id))
        self.track_id += 1
        _v(t, "Name/EffectiveName", name)
        _v(t, "Name/UserName", name)
        _setv(t, "TrackGroupId", -1)  # a template track may have sat inside a group that is not copied
        if use_color:
            _color(t, color)
        # Live keeps return tracks after all regular tracks
        kids = list(self.tracks)
        first_ret = next((i for i, k in enumerate(kids) if k.tag == "ReturnTrack"), len(kids))
        self.tracks.insert(first_ret, t)
        return t

    def set_output(self, t: ET.Element, target: str):
        if not target or target in ("Master", "Main"):
            return
        r = t.find("DeviceChain/AudioOutputRouting")
        if r is None:
            return
        # "Ext 3/4" -> stereo pair starting at output 3, "Ext 3" -> mono output 3
        label = target.replace("Ext", "").strip()
        if "/" in label:
            first = int(label.split("/")[0])
            _v(r, "Target", f"AudioOut/External/S{(first - 1) // 2}")
        else:
            first = int(label)
            _v(r, "Target", f"AudioOut/External/M{first - 1}")
        _v(r, "UpperDisplayString", "Ext. Out")
        _v(r, "LowerDisplayString", label)

    def set_mute(self, t: ET.Element, muted: bool):
        _v(t, "DeviceChain/Mixer/Speaker/Manual", "false" if muted else "true")

    def set_group(self, t: ET.Element, group_track: ET.Element):
        _v(t, "TrackGroupId", group_track.get("Id"))
        r = t.find("DeviceChain/AudioOutputRouting")
        if r is not None:
            _v(r, "Target", "AudioOut/GroupTrack")
            _v(r, "UpperDisplayString", "Group")
            _v(r, "LowerDisplayString", "")

    @staticmethod
    def _events(t: ET.Element) -> ET.Element:
        ms = t.find("DeviceChain/MainSequencer")
        ev = ms.find("Sample/ArrangerAutomation/Events")
        if ev is None:
            ev = ms.find("ClipTimeable/ArrangerAutomation/Events")
        return ev

    # ---------- clips ----------
    def _clip_common(self, c: ET.Element, start: float, length: float, name: str, color: int, annotation: str, num=4, den=4):
        c.set("Time", _fmt(start))
        _v(c, "CurrentStart", _fmt(start))
        _v(c, "CurrentEnd", _fmt(start + length))
        loop = c.find("Loop")
        for k in ("LoopStart", "StartRelative", "HiddenLoopStart"):
            _v(loop, k, 0)
        for k in ("LoopEnd", "OutMarker", "HiddenLoopEnd"):
            _v(loop, k, _fmt(length))
        _v(loop, "LoopOn", "false")
        _v(c, "Name", name)
        _setv(c, "Annotation", annotation)
        _color(c, color)
        ts = c.find("TimeSignature/TimeSignatures/RemoteableTimeSignature")
        if ts is not None:
            _v(ts, "Numerator", num)
            _v(ts, "Denominator", den)
        dis = c.find("Disabled")
        if dis is not None:
            dis.set("Value", "false")

    def midi_clip(self, t, start, length, name, color=0, annotation="", bank_msb=-1, bank_lsb=-1, program=-1):
        c = copy.deepcopy(self.midi_clip_proto)
        self._clip_common(c, start, length, name, color, annotation)
        kt = c.find("Notes/KeyTracks")
        for k in list(kt):
            kt.remove(k)
        nid = c.find("Notes/NoteIdGenerator/NextId")
        if nid is not None:
            nid.set("Value", "1")
        _setv(c, "BankSelectCoarse", bank_msb)
        _setv(c, "BankSelectFine", bank_lsb)
        _setv(c, "ProgramChange", program)
        c.set("Id", str(len(self._events(t))))
        self._events(t).append(c)
        return c

    def audio_clip(self, t, wav: Path, rel_parts: list[str], start: float, warp: list[tuple[float, float]],
                   length: float, name: str, color: int, annotation="", warp_mode: str | None = None,
                   pitch_coarse: int = 0):
        info = sf.info(str(wav))
        c = copy.deepcopy(self.audio_clip_proto)
        self._clip_common(c, start, length, name, color, annotation)
        _v(c, "IsWarped", "true")
        wm_name = warp_mode or self.settings.get("warp_mode", "repitch")
        _v(c, "WarpMode", WARP_MODES.get(wm_name, 3))
        if pitch_coarse and c.find("PitchCoarse") is not None:
            _v(c, "PitchCoarse", int(pitch_coarse))
        wm = c.find("WarpMarkers")
        for m in list(wm):
            wm.remove(m)
        saved = c.find("SavedWarpMarkersForStretched")
        if saved is not None:
            for m in list(saved):
                saved.remove(m)
        for i, (sec, beat) in enumerate(warp):
            ET.SubElement(wm, "WarpMarker", {"Id": str(i), "SecTime": _fmt(sec), "BeatTime": _fmt(beat)})
        fr = c.find("SampleRef/FileRef")
        rp = fr.find("RelativePath")
        if rp is not None and rp.get("Value") is None:  # Live 10: path as child elements
            for e in list(rp):
                rp.remove(e)
            for i, d in enumerate(rel_parts[:-1]):
                ET.SubElement(rp, "RelativePathElement", {"Id": str(i), "Dir": d})
        for tag, val in (("HasRelativePath", "true"), ("RelativePathType", "3"), ("Name", rel_parts[-1])):
            if fr.find(tag) is not None:
                _v(fr, tag, val)
        if fr.find("Path") is not None:  # Live 11+ FileRef: path strings
            _v(fr, "Path", str(wav.resolve()) if self.abs_root is None else str(self.abs_root / "/".join(rel_parts)))
            _v(fr, "RelativePathType", 1)  # relative to the project folder
            fr.find("RelativePath").set("Value", "/".join(rel_parts))
            _setv(fr, "OriginalFileSize", wav.stat().st_size)
            _setv(fr, "OriginalCrc", 0)
        data = fr.find("Data")
        if data is not None:
            data.text = ""
        sh = fr.find("SearchHint")
        if sh is not None:
            ph = sh.find("PathHint")
            if ph is not None:
                for e in list(ph):
                    ph.remove(e)
                for i, d in enumerate(wav.resolve().parent.parts[1:]):
                    ET.SubElement(ph, "RelativePathElement", {"Id": str(i), "Dir": d})
            if sh.find("FileSize") is not None:
                _v(sh, "FileSize", wav.stat().st_size)
            for tag, val in (("Crc", 0), ("HasExtendedInfo", "false")):
                if sh.find(tag) is not None:
                    _v(sh, tag, val)
        sr_el = c.find("SampleRef")
        for tag, val in (("LastModDate", int(wav.stat().st_mtime)), ("DefaultDuration", info.frames),
                         ("DefaultSampleRate", info.samplerate)):
            if sr_el.find(tag) is not None:
                _v(sr_el, tag, val)
        c.set("Id", str(len(self._events(t))))
        self._events(t).append(c)
        return c

    # ---------- song-level ----------
    def add_locator(self, beat: float, name: str):
        self.locators.append((beat, name))

    def finish(self):
        # locators
        loc_root = self.ls.find("Locators/Locators")
        for c in list(loc_root):
            loc_root.remove(c)
        for i, (beat, name) in enumerate(sorted(self.locators)):
            l = ET.SubElement(loc_root, "Locator", {"Id": str(i)})
            ET.SubElement(l, "LomId", {"Value": "0"})
            ET.SubElement(l, "Time", {"Value": _fmt(beat)})
            ET.SubElement(l, "Name", {"Value": name})
            ET.SubElement(l, "Annotation", {"Value": ""})
            ET.SubElement(l, "IsSongStart", {"Value": "false"})
        # tempo + meter automation on the master track
        mixer = self.master.find("DeviceChain/Mixer")
        tempo_id = mixer.find("Tempo/AutomationTarget").get("Id")
        ts_id = mixer.find("TimeSignature/AutomationTarget").get("Id")
        if self.tempo_events:
            _v(mixer, "Tempo/Manual", _fmt(self.tempo_events[0][1]))
        if self.meter_events:
            _v(mixer, "TimeSignature/Manual", self.meter_events[0][1])
        envs = self.master.find("AutomationEnvelopes/Envelopes")
        for c in list(envs):
            envs.remove(c)

        def env(idx, pointee, events, tag):
            e = ET.SubElement(envs, "AutomationEnvelope", {"Id": str(idx)})
            ET.SubElement(ET.SubElement(e, "EnvelopeTarget"), "PointeeId", {"Value": pointee})
            a = ET.SubElement(e, "Automation")
            evs = ET.SubElement(a, "Events")
            for t, v in events:
                ET.SubElement(evs, tag, {"Id": str(self.next_id), "Time": t if isinstance(t, str) else _fmt(t), "Value": _fmt(v) if tag == "FloatEvent" else str(v)})
                self.next_id += 1
            atv = ET.SubElement(a, "AutomationTransformViewState")
            ET.SubElement(atv, "IsTransformPending", {"Value": "false"})
            ET.SubElement(atv, "TimeAndValueTransforms")

        tev = []
        for i, (beat, bpm) in enumerate(sorted(self.tempo_events)):
            if i == 0:
                tev.append((FIRST_EVENT, bpm))
            elif tev and float(tev[-1][1]) != bpm:
                tev.append((beat - 1e-4, tev[-1][1]))  # hold, then step: Live draws a step change
                tev.append((beat, bpm))
        mev = []
        for i, (beat, val) in enumerate(sorted(self.meter_events)):
            if i == 0:
                mev.append((FIRST_EVENT, val))
            elif mev[-1][1] != val:
                mev.append((beat, val))
        env(0, ts_id, mev or [(FIRST_EVENT, 201)], "EnumEvent")
        env(1, tempo_id, tev or [(FIRST_EVENT, 120)], "FloatEvent")
        _v(self.ls, "NextPointeeId", self.next_id + 10)
        _v(self.ls, "AutomationMode", "true")

    def save(self, path: Path):
        self.finish()
        write_als(self.tree, path)


# ---------------------------------------------------------------------------

def _link_or_copy(src: Path, dst: Path):
    """Put a copy of src at dst. On APFS this is a clone: instant, no extra disk, and editing the
    exported file can never touch the library original (a hard link could)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    asd = dst.with_name(dst.name + ".asd")
    if dst.exists():
        st, dt = src.stat(), dst.stat()
        if st.st_size == dt.st_size and int(st.st_mtime) == int(dt.st_mtime):
            return
        dst.unlink()
    if asd.exists():
        asd.unlink()
    if sys.platform == "darwin":
        import subprocess
        if subprocess.run(["cp", "-c", "-p", str(src), str(dst)], capture_output=True).returncode == 0:
            return
    shutil.copy2(src, dst)


def export(lib, song_ids: list[str], out_dir: Path, set_name: str, settings: dict | None = None,
           template: Path | None = None) -> Path:
    """Write `<set_name> Project/<set_name>.als` with every song in order. Returns the .als path."""
    settings = settings or lib.settings()
    fmt = settings.get("locator_format", "plain")
    proj = out_dir / f"{set_name} Project"
    proj.mkdir(parents=True, exist_ok=True)
    b = Builder(settings, template)
    groups = {g["name"]: g for g in settings["groups"]}
    outs = settings.get("outputs", {})

    songs = [lib.song(sid) for sid in song_ids]
    sec_track_name = "+SECTIONS" if fmt == "ableset" else "SECTIONS"
    song_t = b._new_track("midi", "SONG", 0, "SONG")
    sec_t = b._new_track("midi", sec_track_name, 0, "SECTIONS")
    has_loops = any(sec.get("loop") for s in songs for sec in (s.get("sections") or []))
    loop_t = b._new_track("midi", "LOOP", 60, "LOOP") if has_loops else None
    first_loop: tuple[float, float] | None = None
    click_t = b._new_track("audio", "CLICK", 69, "CLICK")
    cue_t = b._new_track("audio", "CUES", 26, "CUES")
    ltc_t = b._new_track("audio", "LTC", 14, "LTC")
    for t, role in ((click_t, "CLICK"), (cue_t, "CUES"), (ltc_t, "LTC")):
        b.set_output(t, outs.get(role, "Master"))
    if settings.get("ltc_muted", True) or not settings.get("ltc_enabled", True):
        b.set_mute(ltc_t, True)  # keep LTC muted by default so timecode never hits Main PA
    lyric_t = None
    if fmt == "ableset" and any(s.get("lyrics") for s in songs):
        lyric_t = b._new_track("midi", "+LYRICS", 0, "LYRICS")
    ref_t = None
    if any(s.get("reference") for s in songs):
        ref_t = b._new_track("audio", "REF", 60, "REF")
        b.set_mute(ref_t, True)

    # preset tracks, one per device used anywhere in the set
    devices = []
    for s in songs:
        for p in s.get("presets") or []:
            if p["device"] not in devices:
                devices.append(p["device"])
    preset_tracks = {d: b._new_track("midi", d, 45, d) for d in devices}

    # stem tracks: one per (group, stem name) across the set, ordered by group
    order = [g["name"] for g in settings["groups"]]
    stem_keys = []
    track_name = {}  # (song index, stem index) -> track key; two stems with one name in a song get "Name 2"
    for si, s in enumerate(songs):
        used = {}
        for ti, st in enumerate(s["stems"]):
            base = st.get("display_name") or st["name"]
            g = st.get("group", "Other")
            used[(g, base)] = used.get((g, base), 0) + 1
            n = base if used[(g, base)] == 1 else f"{base} {used[(g, base)]}"
            k = (g, n)
            track_name[(si, ti)] = k
            if k not in stem_keys:
                stem_keys.append(k)
    first_seen = {k: i for i, k in enumerate(stem_keys)}
    stem_keys.sort(key=lambda k: (order.index(k[0]) if k[0] in order else 99, first_seen[k]))
    stem_tracks = {}
    group_tracks = {}
    for g, n in stem_keys:
        if b.group_proto is not None and g not in group_tracks:
            gt = b._new_track("group", g.upper(), groups.get(g, {}).get("color", 59), g)
            b.set_output(gt, outs.get(g, outs.get("Stems", "Master")))
            group_tracks[g] = gt
        t = b._new_track("audio", n, groups.get(g, {}).get("color", 59), g)
        if g in group_tracks:
            b.set_group(t, group_tracks[g])
        else:
            b.set_output(t, outs.get(g, outs.get("Stems", "Master")))
        stem_tracks[(g, n)] = t

    # tracks from the user template that ride along untouched (e.g. STUTTER: a MIDI track from the
    # controller into Stutter Edit on Main, so a gesture can cover a train wreck)
    carried = {}  # template track id -> new track
    for name in settings.get("carry_tracks") or []:
        proto = b.role_protos.get(str(name).upper())
        if proto is not None and proto.tag in ("MidiTrack", "AudioTrack"):
            nt = b._new_track("midi" if proto.tag == "MidiTrack" else "audio", b._track_name(proto) or name, 0, name)
            carried[proto.get("Id")] = nt

    pos = 0.0  # arrangement beat where the current song (its count-in) begins
    gap_bars = int(settings.get("gap_bars", 2))
    for idx, s in enumerate(songs):
        meter = s.get("meter") or [{"bar": 0, "num": 4, "den": 4}]
        segs = tempo_segments(s)
        num0, den0 = meter_at(meter, 0)
        ci = render.count_in_bars(s, settings)
        ci_beats = ci * quarters_per_bar(num0, den0)
        bar0 = pos + ci_beats
        bars = song_length_bars(s)
        song_beats = bar_to_beat(meter, bars)
        total_beats = ci_beats + song_beats
        title = s["title"]
        folder = f"{idx + 1:02d} {_safe(title)}"  # numbered: two songs with one title never share files
        meta = json.dumps({"song_id": s["id"], "bar0": bar0, "count_in": ci, "media": folder})
        color = idx % 70

        # tempo and meter
        b.tempo_events.append((pos, segs[0].bpm))
        for seg in segs[1:]:
            b.tempo_events.append((bar0 + seg.beat, seg.bpm))
        b.meter_events.append((pos, time_sig_enum(num0, den0)))
        for m in meter[1:]:
            b.meter_events.append((bar0 + bar_to_beat(meter, m["bar"]), time_sig_enum(m["num"], m["den"])))

        # locators
        if fmt == "setlist":
            tags = "".join(f" [{x}]" for x in (s.get("key"), f"{segs[0].bpm:g}") if x)
            b.add_locator(pos, f"#{title}{tags}")
            for sec in s.get("sections") or []:
                lname = f"{sec['name']} [LOOP]" if sec.get("loop") else sec["name"]
                b.add_locator(bar0 + bar_to_beat(meter, sec["start_bar"]), lname)
        else:
            b.add_locator(pos, title)
        if fmt == "plain":
            for sec in s.get("sections") or []:
                lname = f"{sec['name']} [LOOP]" if sec.get("loop") else sec["name"]
                b.add_locator(bar0 + bar_to_beat(meter, sec["start_bar"]), f"{title}: {lname}")
        if fmt == "ableset" and settings.get("ableset_stop", True):
            b.add_locator(pos + total_beats, "STOP")
        if fmt == "setlist" and settings.get("setlist_playnext", False):
            b.add_locator(pos + total_beats, "PLAYNEXT")

        # SONG, SECTIONS, and LOOP clips (metadata in the clip annotation drives re-import)
        b.midi_clip(song_t, pos, total_beats, title, color, meta)
        for sec in s.get("sections") or []:
            st = bar0 + bar_to_beat(meter, sec["start_bar"])
            ln = bar_to_beat(meter, sec["start_bar"] + sec["bars"]) - bar_to_beat(meter, sec["start_bar"])
            if sec.get("loop"):
                sec_label = f"{sec['name']} >LOOP" if fmt == "ableset" else f"{sec['name']} [LOOP]"
            else:
                sec_label = sec["name"]
            b.midi_clip(sec_t, st, ln, sec_label, color, json.dumps({"song_id": s["id"], "start_bar": sec["start_bar"], "loop": bool(sec.get("loop"))}))
            if sec.get("loop") and loop_t is not None:
                b.midi_clip(loop_t, st, ln, f"LOOP: {sec['name']}", 60, json.dumps({"song_id": s["id"], "start_bar": sec["start_bar"]}))
                if first_loop is None:
                    first_loop = (st, ln)

        # lyrics clips for AbleSet: one clip per line, placed at its beat
        if lyric_t is not None:
            lines = sorted(s.get("lyrics") or [], key=lambda l: l["beat"])
            for i, ln in enumerate(lines):
                end = lines[i + 1]["beat"] if i + 1 < len(lines) else song_beats
                b.midi_clip(lyric_t, bar0 + ln["beat"], max(0.25, end - ln["beat"]), ln["text"], color)

        # rendered audio
        rdir = lib.song_dir(s["id"]) / "renders"
        files = render.render_all(s, settings, rdir, idx)
        media = proj / "Samples" / "Imported" / folder
        media.mkdir(parents=True, exist_ok=True)

        def grid_warp(audio_sec_at_bar0: float, start_sec: float, file_dur: float, use_segs=None):
            """Warp markers mapping audio seconds to clip beats (clip beat 0 = start_sec)."""
            ws = use_segs or segs
            clip_start_beat = bar0 - (audio_sec_at_bar0 - start_sec) * ws[0].bpm / 60.0
            marks = [(start_sec, 0.0)]
            for seg in ws:
                if seg.beat <= 0:
                    continue
                sec = audio_sec_at_bar0 + _beat_to_sec(ws, seg.beat)
                if start_sec < sec < file_dur:
                    marks.append((sec, bar0 + seg.beat - clip_start_beat))
            end_beat = bar0 + sec_to_beat(ws, file_dur - audio_sec_at_bar0) - clip_start_beat
            marks.append((file_dur, end_beat))
            return clip_start_beat, marks

        stem_segs = tempo_segments({"meter": meter, "tempo_map": s["warp_tempo_map"]}) if s.get("warp_tempo_map") else segs

        for role, t in (("CLICK", click_t), ("CUES", cue_t), ("LTC", ltc_t)):
            dst = media / f"{role}.wav"
            if dst.exists():
                dst.unlink()
            asd = dst.with_name(dst.name + ".asd")
            if asd.exists():
                asd.unlink()
            shutil.copy2(files[role], dst)
            dur = sf.info(str(dst)).duration
            start_beat, marks = grid_warp(ci_beats * 60.0 / segs[0].bpm, 0.0, dur, segs)
            length = min(total_beats, marks[-1][1])
            b.audio_clip(t, dst, ["Samples", "Imported", folder, dst.name], start_beat, marks, length,
                         f"{title} {role}", color, warp_mode="repitch")

        stems_dir = lib.song_dir(s["id"]) / "stems"
        offset = float(s.get("offset_sec", 0.0))
        ci_sec = ci_beats * 60.0 / stem_segs[0].bpm
        start_sec = max(0.0, offset - ci_sec)
        transpose = int(s.get("transpose", 0) or 0)
        for ti, st in enumerate(s["stems"]):
            src = stems_dir / st["file"]
            dst = media / st["file"]
            _link_or_copy(src, dst)
            dur = sf.info(str(dst)).duration
            start_beat, marks = grid_warp(offset, start_sec, dur, stem_segs)
            length = min(marks[-1][1], pos + total_beats - start_beat)
            t = stem_tracks[track_name[(idx, ti)]]
            st_pitch = 0 if (st.get("group", "").lower() == "drums") else transpose
            c = b.audio_clip(t, dst, ["Samples", "Imported", folder, dst.name], start_beat, marks, length,
                             st.get("display_name") or st["name"], color, pitch_coarse=st_pitch)
            if st.get("mute") or _full_kit_duplicate(s, st):
                _v(c, "Disabled", "true")
        if s.get("reference") and ref_t is not None:
            src = lib.song_dir(s["id"]) / s["reference"]
            dst = media / Path(s["reference"]).name
            _link_or_copy(src, dst)
            dur = sf.info(str(dst)).duration
            start_beat, marks = grid_warp(offset, start_sec, dur, stem_segs)
            b.audio_clip(ref_t, dst, ["Samples", "Imported", folder, dst.name], start_beat, marks,
                         min(marks[-1][1], pos + total_beats - start_beat), f"{title} REF", color, pitch_coarse=transpose)

        # preset patch changes
        for p in s.get("presets") or []:
            # "start" (or no bar) sends the patch at the top of the count-in so the sound is ready
            bar = p.get("bar", "start")
            st_beat = pos if bar in (None, "start") else bar0 + bar_to_beat(meter, int(bar))
            b.midi_clip(preset_tracks[p["device"]], st_beat, 1.0, p.get("name") or f"PC {p['program'] + 1}", color, "",
                        p.get("bank_msb", -1), p.get("bank_lsb", -1), p["program"])

        pos += total_beats + gap_bars * quarters_per_bar(num0, den0)

    if first_loop is not None:
        tr = b.ls.find("Transport")
        if tr is not None:
            _v(tr, "LoopStart", _fmt(first_loop[0]))
            _v(tr, "LoopLength", _fmt(first_loop[1]))
            _v(tr, "LoopOn", "false")
    _route_carried(b, carried, [t for t in stem_tracks.values()], list(group_tracks.values()),
                   settings.get("stutter_bus", "STUTTER"))
    als = proj / f"{set_name}.als"
    b.save(als)
    from .sync import write_setmap
    write_setmap(proj / f"{set_name}.setmap.json", lib, song_ids, settings)
    return als


_FULL_DRUM_NAMES = ("drums", "drum", "drum kit", "kit", "full drums", "drums full")
_KIT_PIECES = ("kick", "snare", "hat", "cymbal", "tom")


def _full_kit_duplicate(song: dict, st: dict) -> bool:
    """A full Drums stem plays the same kit as split kick/snare/hat stems in the same song
    (12-stem splitters give both). Playing both doubles the drums, so the full stem is disabled
    when at least two unmuted kit pieces are present."""
    name = (st.get("display_name") or st.get("name") or "").lower().strip()
    if name not in _FULL_DRUM_NAMES:
        return False
    pieces = 0
    for o in song.get("stems") or []:
        if o is st or o.get("mute"):
            continue
        on = (o.get("display_name") or o.get("name") or "").lower()
        if any(k in on for k in _KIT_PIECES):
            pieces += 1
    return pieces >= 2


_TRACK_REF = re.compile(r"^(AudioIn|AudioOut|MidiIn|MidiOut)/Track\.(\d+)/(.*)$")
_RESET = {"AudioIn": ("AudioIn/None", "No Input", ""), "AudioOut": ("AudioOut/Main", "Main", ""),
          "MidiIn": ("MidiIn/External.All/-1", "Ext: All Ins", ""), "MidiOut": ("MidiOut/None", "None", "")}


def _set_route(r: ET.Element, target: str, upper: str, lower: str):
    _v(r, "Target", target)
    _v(r, "UpperDisplayString", upper)
    _v(r, "LowerDisplayString", lower)


def _route_carried(b, carried: dict, stems: list, groups: list, bus_name: str):
    """Fix track-to-track routing after the export renumbered every track.
    Live stores "MIDI To STUTTER / Stutter Edit" and "Audio To STUTTER / Track In" by track id.
    - routes between carried tracks (STUTTER MIDI -> STUTTER) are pointed at their new ids;
    - any other route to a template track id is reset (to Main / None) so nothing points at a
      track that is gone or, worse, at the wrong one;
    - the stems (or their groups) then feed the bus (STUTTER) through Track In, so a Stutter
      Edit gesture replaces what the audience hears. CLICK, CUES, LTC and REF never go there."""
    idmap = {old: t.get("Id") for old, t in carried.items()}
    carried_ids = set(idmap.values())
    for t in b.tracks:
        if t.tag not in ("AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack"):
            continue
        for tag in ("AudioInputRouting", "AudioOutputRouting", "MidiInputRouting", "MidiOutputRouting"):
            r = t.find(f"DeviceChain/{tag}")
            if r is None or r.find("Target") is None:
                continue
            m = _TRACK_REF.match(r.find("Target").get("Value") or "")
            if not m:
                continue
            kind, old, rest = m.groups()
            if t.get("Id") in carried_ids and old in idmap:
                _v(r, "Target", f"{kind}/Track.{idmap[old]}/{rest}")
            else:
                _set_route(r, *_RESET[kind])
    bus = next((t for t in carried.values() if t.tag == "AudioTrack" and b._track_name(t).upper() == str(bus_name).upper()), None)
    if bus is None:
        return
    feeds = [g for g in groups] + [t for t in stems if (t.find("TrackGroupId") is None or t.find("TrackGroupId").get("Value") == "-1")]
    for t in feeds:
        r = t.find("DeviceChain/AudioOutputRouting")
        if r is not None:
            _set_route(r, f"AudioOut/Track.{bus.get('Id')}/TrackIn", b._track_name(bus), "Track In")
    if feeds:
        r = bus.find("DeviceChain/AudioInputRouting")
        if r is not None:  # keep bus Audio From = No Input; tracks routed to Track In sum automatically without a cycle
            _set_route(r, *_RESET["AudioIn"])


def _safe(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum() or ch in " _-.()").strip() or "song"


def _beat_to_sec(segs, beat):
    from .timeline import beat_to_sec
    return beat_to_sec(segs, beat)


# ---------------------------------------------------------------------------
# Re-import

def _clips(track: ET.Element):
    for c in track.iter():
        if c.tag in ("MidiClip", "AudioClip"):
            yield c


def read_set(path: Path) -> dict:
    """Pull locators, tempo, and the SONG/SECTIONS clip structure out of a Live set."""
    root = read_als(path).getroot()
    ls = root.find("LiveSet")
    out = {"creator": root.get("Creator"), "locators": [], "tempo": [], "tracks": []}
    for l in ls.iter("Locator"):
        out["locators"].append((float(l.find("Time").get("Value")), l.find("Name").get("Value")))
    master = main_track(ls)
    mixer = master.find("DeviceChain/Mixer")
    tempo_id = mixer.find("Tempo/AutomationTarget").get("Id")
    out["tempo_manual"] = float(mixer.find("Tempo/Manual").get("Value"))
    for e in master.iter("AutomationEnvelope"):
        if e.find("EnvelopeTarget/PointeeId").get("Value") == tempo_id:
            out["tempo"] = [(float(ev.get("Time")), float(ev.get("Value"))) for ev in e.iter("FloatEvent")]
    for t in ls.find("Tracks"):
        name = Builder._track_name(t)
        clips = []
        for c in _clips(t):
            clips.append({
                "start": float(c.find("CurrentStart").get("Value")),
                "end": float(c.find("CurrentEnd").get("Value")),
                "name": c.find("Name").get("Value"),
                "annotation": (c.find("Annotation").get("Value") if c.find("Annotation") is not None else ""),
                "disabled": (c.find("Disabled") is not None and c.find("Disabled").get("Value") == "true"),
                "file": _clip_file(c),
            })
        speaker = t.find("DeviceChain/Mixer/Speaker/Manual")
        out["tracks"].append({"kind": t.tag, "name": name, "clips": clips,
                              "muted": speaker is not None and speaker.get("Value") == "false"})
    return out


def _clip_file(c: ET.Element):
    fr = c.find("SampleRef/FileRef")
    if fr is None:
        return None
    p = fr.find("Path")
    if p is not None and p.get("Value"):
        return p.get("Value")
    rp = fr.find("RelativePath")
    name = fr.find("Name").get("Value") if fr.find("Name") is not None else ""
    if rp is not None and rp.get("Value"):
        return rp.get("Value")
    if rp is not None:
        return "/".join([e.get("Dir") for e in rp] + [name])
    return name


def update_from_set(lib, path: Path) -> list[str]:
    """Apply section and tempo edits made in Live back to the songs. Stem audio is untouched.
    Returns the ids of songs updated."""
    info = read_set(path)
    by_name = {t["name"]: t for t in info["tracks"]}
    song_track = by_name.get("SONG")
    sec_track = by_name.get("+SECTIONS") or by_name.get("SECTIONS")
    if not song_track:
        raise ValueError("this set has no SONG track; it was not exported from StageBuilder")
    updated = []
    tempo = sorted(info["tempo"]) or [(-1e9, info["tempo_manual"])]

    def tempo_at(beat):
        v = tempo[0][1]
        for t, val in tempo:
            if t <= beat + 1e-3:
                v = val
        return v
    for sc in song_track["clips"]:
        try:
            meta = json.loads(sc["annotation"] or "{}")
        except json.JSONDecodeError:
            continue
        sid = meta.get("song_id")
        if not sid:
            continue
        try:
            song = lib.song(sid)
        except KeyError:
            continue
        meter = song.get("meter") or []
        bar0 = float(meta["bar0"])
        # the user may have moved the SONG clip; follow it
        moved = sc["start"] - (bar0 - meta.get("count_in", 0) * quarters_per_bar(*meter_at(meter, 0)))
        bar0 += moved
        if sec_track:
            secs = []
            for c in sorted(sec_track["clips"], key=lambda c: c["start"]):
                if sc["start"] - 1e-3 <= c["start"] < sc["end"] - 1e-3:
                    from .timeline import beat_to_bar
                    a = beat_to_bar(meter, max(0.0, c["start"] - bar0))
                    e = beat_to_bar(meter, max(0.0, c["end"] - bar0))
                    raw_nm = c["name"]
                    is_loop = raw_nm.endswith(" [LOOP]") or raw_nm.endswith(" >LOOP")
                    clean_nm = raw_nm[:-7] if raw_nm.endswith(" [LOOP]") else (raw_nm[:-6] if raw_nm.endswith(" >LOOP") else raw_nm)
                    secs.append({"name": clean_nm, "start_bar": int(round(a)), "bars": max(1, int(round(e - a))),
                                 "cue": not c["disabled"], "loop": is_loop})
            if secs:
                old = {s["name"]: s for s in song.get("sections") or []}
                for s in secs:  # keep per-section settings by name
                    if s["name"] in old:
                        s["loop"] = s["loop"] or old[s["name"]].get("loop", False)
                        if "cue_text" in old[s["name"]]:
                            s["cue_text"] = old[s["name"]]["cue_text"]
                song["sections"] = secs
        # tempo at bar 0 (single-tempo songs)
        new_bpm = tempo_at(bar0 + 0.01)
        if len(song["tempo_map"]) == 1 and abs(new_bpm - song["tempo_map"][0]["bpm"]) > 0.005:
            song["tempo_map"][0]["bpm"] = round(new_bpm, 3)
        # deactivated stem clips (or a muted track) mute the stem; clips are matched by this song's folder
        folder = meta.get("media")
        for st in song["stems"]:
            for t in info["tracks"]:
                for c in t["clips"]:
                    f = (c["file"] or "").replace("\\", "/")
                    if folder and f.endswith(f"/{folder}/{st['file']}") or (not folder and f.endswith("/" + st["file"])
                                                                           and sc["start"] - 1e-3 <= c["end"] and c["start"] < sc["end"]):
                        st["mute"] = c["disabled"] or t["muted"]
        lib.snapshot("song", sid, json.dumps(song, indent=2, sort_keys=True), f"before update from {path.name}")
        lib.save_song(song)
        updated.append(sid)
    return updated


def import_project(lib, als_path: Path, title: str | None = None) -> list[str]:
    """Import a Live project made elsewhere as one song: audio clips become stems (each file once),
    locators after the first clip become sections (4/4 assumed). Run Analyze afterwards for key and chords."""
    info = read_set(als_path)
    base = als_path.parent
    bpm = info["tempo"][0][1] if info["tempo"] else info["tempo_manual"]
    song = lib.new_song(title or als_path.stem)
    song["tempo_map"] = [{"bar": 0, "bpm": round(bpm, 3)}]
    seen = set()
    first_clip = None
    for t in info["tracks"]:
        if t["kind"] != "AudioTrack":
            continue
        for c in t["clips"]:
            if not c["file"]:
                continue
            p = Path(c["file"])
            if not p.is_absolute():
                p = base / p
            if not p.exists() or p in seen:
                continue
            seen.add(p)
            lib.add_stem(song["id"], p, name=f"{t['name']}{p.suffix}" if t["name"] else p.name)
            first_clip = c["start"] if first_clip is None else min(first_clip, c["start"])
    song = lib.song(song["id"])
    start = first_clip or 0.0
    secs = [(b, n) for b, n in info["locators"] if b >= start - 1e-3]
    for i, (beat, name) in enumerate(secs):
        end = secs[i + 1][0] if i + 1 < len(secs) else None
        a = int(round((beat - start) / 4))
        bars = int(round((end - beat) / 4)) if end else 8
        song["sections"].append({"name": name, "start_bar": a, "bars": max(1, bars), "cue": True, "loop": False})
    lib.save_song(song)
    return [song["id"]]
