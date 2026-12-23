"""Local library: songs, setlists, settings, and version snapshots.

Layout (default ~/StageBuilder Library, override with SB_LIBRARY):
  songs/<id>/song.json      song data
  songs/<id>/stems/         original stem audio (never modified)
  songs/<id>/renders/       generated click, cues, LTC
  setlists/<id>.json
  settings.json
  presets.json              device preset library (patch changes)
  versions/<kind>-<id>/<stamp>.json   snapshot taken before every save
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

_lock = threading.RLock()

DEFAULT_GROUPS = [
    {"name": "Drums", "color": 69, "keywords": ["kick", "snare", "drum", "hat", "tom", "overhead", "oh", "room", "perc", "cymbal", "clap", "shaker", "tamb"]},
    {"name": "Bass", "color": 3, "keywords": ["bass", "sub", "808", "synth bass", "synthbass", "bass guitar", "bass gtr", "keybass", "key bass"]},
    {"name": "Keys", "color": 13, "keywords": ["key", "piano", "organ", "b3", "rhodes", "wurli", "synth", "pad", "strings", "str"]},
    {"name": "Guitars", "color": 9, "keywords": ["gtr", "guitar", "acoustic", "electric"]},
    {"name": "Vocals", "color": 20, "keywords": ["vox", "vocal", "bgv", "bv", "choir", "lead", "harmony", "alto", "tenor", "soprano"]},
    {"name": "FX", "color": 40, "keywords": ["fx", "sfx", "riser", "sweep", "loop"]},
    {"name": "Guide", "color": 0, "keywords": ["click", "guide", "cues", "count", "countin", "count in", "metronome"], "mute": True},
    {"name": "Other", "color": 59, "keywords": []},
]

DEFAULT_SETTINGS = {
    "groups": DEFAULT_GROUPS,
    "outputs": {  # Live output routing target per header track / group; "Master" means main out
        "CLICK": "Master", "CUES": "Master", "LTC": "Master", "Stems": "Master",
    },
    # tempo_mode: how Live plays a song whose drummer drifts (the beat map is in warp_tempo_map)
    #   "whole":  one whole-number BPM per song; stems warped onto it (click steady, changes song to song)
    #   "follow": tempo automation follows the drummer bar by bar; stems untouched; click follows
    #   "fixed":  one tempo, no beat map (old behaviour)
    "tempo_mode": "whole",
    # template tracks copied into every export as they are (routing, devices, MIDI input):
    # STUTTER MIDI = your controller into Stutter Edit; STUTTER = audio track holding Stutter Edit
    "carry_tracks": ["STUTTER MIDI", "STUTTER"],
    "stutter_bus": "STUTTER",    # stems (not click/cues/LTC) feed this carried track via Track In
    "ltc_enabled": True,      # False mutes the LTC track (rig has no timecode output)
    "ltc_fps": 30,
    "ltc_start_hour": 1,
    "ltc_per_song": True,        # each song in a setlist gets its own hour
    "ltc_muted": True,           # mute LTC track by default so timecode never hits Main PA
    "locator_format": "setlist", # setlist (one per song) | ableset | plain
    "gap_bars": 2,
    "count_in_bars": 1,
    "click_sound": "wood",       # wood | beep | clave | rim
    "click_pitch": 0.0,          # -6 to +6 semitones
    "cue_voice": "Samantha",
    "cue_lead_beats": 4,         # spoken cue lands this many beats before the section
    "sample_rate": 48000,
    "midi_clock_port": "IAC Driver Bus 1",
    "mtc_out_port": "",
    "ui_look": "obsidian",
    "ui_unified": False,
}

_slug_re = re.compile(r"[^A-Za-z0-9 _.-]+")


def _same_content(a: str, b: str) -> bool:
    """Equal apart from the 'updated' timestamp (every autosave changes it)."""
    try:
        ja, jb = json.loads(a), json.loads(b)
    except json.JSONDecodeError:
        return a == b
    if isinstance(ja, dict) and isinstance(jb, dict):
        ja.pop("updated", None)
        jb.pop("updated", None)
    return ja == jb


def slug(s: str) -> str:
    return _slug_re.sub("", s).strip() or "untitled"


class Library:
    def __init__(self, root: str | os.PathLike | None = None):
        self.root = Path(root or os.environ.get("SB_LIBRARY") or Path.home() / "StageBuilder Library")
        for d in ("songs", "setlists", "versions", "exports"):
            (self.root / d).mkdir(parents=True, exist_ok=True)

    # ---------- generic json ----------
    def _read(self, p: Path, default=None):
        if not p.exists():
            return default
        return json.loads(p.read_text())

    def _write(self, p: Path, data, kind: str | None = None, ident: str | None = None):
        with _lock:
            if kind and p.exists():
                self.snapshot(kind, ident, p.read_text())
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
            os.replace(tmp, p)

    # ---------- settings ----------
    def settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        s.update(self._read(self.root / "settings.json", {}) or {})
        return s

    def save_settings(self, s: dict):
        self._write(self.root / "settings.json", s, "settings", "global")

    def presets(self) -> list:
        return self._read(self.root / "presets.json", []) or []

    def save_presets(self, p: list):
        self._write(self.root / "presets.json", p, "presets", "global")

    # ---------- songs ----------
    def song_dir(self, sid: str) -> Path:
        return self.root / "songs" / sid

    def list_songs(self) -> list[dict]:
        out = []
        for d in sorted((self.root / "songs").iterdir()):
            s = self._read(d / "song.json")
            if s:
                out.append({k: s.get(k) for k in ("id", "title", "artist", "key", "tempo_map", "duration_sec", "updated")})
        return sorted(out, key=lambda s: (s["title"] or "").lower())

    def new_song(self, title: str, artist: str = "") -> dict:
        sid = uuid.uuid4().hex[:10]
        d = self.song_dir(sid)
        (d / "stems").mkdir(parents=True)
        (d / "renders").mkdir()
        song = {
            "id": sid, "title": title, "artist": artist, "key": "", "tempo_map": [{"bar": 0, "bpm": 120.0}],
            "meter": [{"bar": 0, "num": 4, "den": 4}], "offset_sec": 0.0, "count_in_bars": None,
            "click_mult": 1.0, "sections": [], "stems": [], "chords": [], "lyrics": [], "lyrics_text": "",
            "presets": [], "notes": "", "duration_sec": 0.0, "ltc_start": None,
            "created": time.time(), "updated": time.time(),
        }
        self._write(d / "song.json", song)
        return song

    def song(self, sid: str) -> dict:
        s = self._read(self.song_dir(sid) / "song.json")
        if not s:
            raise KeyError(sid)
        return s

    def save_song(self, song: dict) -> dict:
        song["updated"] = time.time()
        self._write(self.song_dir(song["id"]) / "song.json", song, "song", song["id"])
        return song

    def delete_song(self, sid: str):
        for p in (self.root / "setlists").glob("*.json"):  # take it out of every setlist first
            sl = self._read(p)
            if sid in sl.get("songs", []):
                sl["songs"] = [x for x in sl["songs"] if x != sid]
                self.save_setlist(sl)
        d = self.song_dir(sid)
        trash = self.root / ".trash"
        trash.mkdir(exist_ok=True)
        shutil.move(str(d), str(trash / f"{sid}-{int(time.time())}"))

    def add_stem(self, sid: str, src: Path, name: str | None = None) -> dict:
        song = self.song(sid)
        dest_dir = self.song_dir(sid) / "stems"
        fname = slug(name or src.name)
        dest = dest_dir / fname
        n = 1
        while dest.exists():
            dest = dest_dir / f"{Path(fname).stem} ({n}){Path(fname).suffix}"
            n += 1
        shutil.copy2(src, dest)
        group = self.route_stem(Path(dest.name).stem)
        # a click or guide stem that came with the multitrack would double StageBuilder's own: muted by default
        muted = any(g["name"] == group and g.get("mute") for g in self.settings()["groups"])
        stem = {"file": dest.name, "name": Path(dest.name).stem, "group": group, "mute": muted}
        song["stems"].append(stem)
        self.save_song(song)
        return stem

    def route_stem(self, name: str) -> str:
        """Keyword pre-routing: longest keyword match wins."""
        n = name.lower()
        best, best_len = "Other", 0
        for g in self.settings()["groups"]:
            for kw in g.get("keywords", []):
                if re.search(rf"(^|[^a-z]){re.escape(kw.lower())}", n) and len(kw) > best_len:
                    best, best_len = g["name"], len(kw)
        return best

    # ---------- setlists ----------
    def list_setlists(self) -> list[dict]:
        out = []
        for p in sorted((self.root / "setlists").glob("*.json")):
            s = self._read(p)
            out.append({"id": s["id"], "name": s["name"], "date": s.get("date", ""), "count": len(s["songs"])})
        return out

    def new_setlist(self, name: str, date: str = "") -> dict:
        sl = {"id": uuid.uuid4().hex[:10], "name": name, "date": date, "songs": [], "notes": "", "updated": time.time()}
        self._write(self.root / "setlists" / f"{sl['id']}.json", sl)
        return sl

    def setlist(self, lid: str) -> dict:
        s = self._read(self.root / "setlists" / f"{lid}.json")
        if not s:
            raise KeyError(lid)
        return s

    def save_setlist(self, sl: dict) -> dict:
        sl["updated"] = time.time()
        self._write(self.root / "setlists" / f"{sl['id']}.json", sl, "setlist", sl["id"])
        return sl

    # ---------- versions ----------
    def _vdir(self, kind: str, ident: str) -> Path:
        d = self.root / "versions" / f"{kind}-{ident}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def snapshot(self, kind: str, ident: str, text: str, label: str = ""):
        d = self._vdir(kind, ident)
        existing = sorted(d.glob("*.json"))
        if existing and _same_content(existing[-1].read_text(), text):
            return
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time()*1000)%1000:03d}"
        (d / f"{stamp}.json").write_text(text)
        if label:
            (d / f"{stamp}.label").write_text(label)
        # keep the last 300 snapshots per item
        for old in sorted(d.glob("*.json"))[:-300]:
            old.unlink()
            old.with_suffix(".label").unlink(missing_ok=True)

    def versions(self, kind: str, ident: str) -> list[dict]:
        d = self._vdir(kind, ident)
        out = []
        for p in sorted(d.glob("*.json"), reverse=True):
            lab = p.with_suffix(".label")
            out.append({"stamp": p.stem, "label": lab.read_text() if lab.exists() else "", "size": p.stat().st_size})
        return out

    def _current_path(self, kind: str, ident: str) -> Path:
        return {
            "song": lambda: self.song_dir(ident) / "song.json",
            "setlist": lambda: self.root / "setlists" / f"{ident}.json",
            "settings": lambda: self.root / "settings.json",
            "presets": lambda: self.root / "presets.json",
        }[kind]()

    def diff(self, kind: str, ident: str, stamp: str) -> str:
        old = (self._vdir(kind, ident) / f"{stamp}.json").read_text().splitlines()
        cur_p = self._current_path(kind, ident)
        cur = cur_p.read_text().splitlines() if cur_p.exists() else []
        return "\n".join(difflib.unified_diff(old, cur, f"version {stamp}", "current", lineterm="", n=2))

    def restore(self, kind: str, ident: str, stamp: str):
        data = json.loads((self._vdir(kind, ident) / f"{stamp}.json").read_text())
        self._write(self._current_path(kind, ident), data, kind, ident)
        return data
