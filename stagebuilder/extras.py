"""Setlist PDF, ChordPro charts, timed lyrics, Planning Center import, cloud stem links."""
from __future__ import annotations

import base64
import re
import zipfile
from pathlib import Path

from .timeline import bar_to_beat, beat_to_sec, tempo_segments

# ---------------------------------------------------------------- PDF

def setlist_pdf(lib, setlist: dict, path: Path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet

    from . import render
    st = lib.settings()
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.6 * inch, bottomMargin=0.6 * inch, title=setlist["name"])
    story = [Paragraph(f"<font size=22><b>{_esc(setlist['name'])}</b></font>", styles["Title"])]
    if setlist.get("date"):
        story.append(Paragraph(_esc(setlist["date"]), styles["Normal"]))
    story.append(Spacer(1, 12))
    rows = [["#", "Song", "Key", "BPM", "Length", "Timecode", "Sections"]]
    total = 0.0
    for i, sid in enumerate(setlist["songs"]):
        s = lib.song(sid)
        segs = tempo_segments(s)
        meter = s.get("meter") or []
        from .timeline import song_length_bars
        dur = beat_to_sec(segs, bar_to_beat(meter, song_length_bars(s)))
        total += dur
        tc = render.song_start_tc(s, st, i)
        bpm = "/".join(f"{t['bpm']:g}" for t in s["tempo_map"])
        secs = " ".join(_abbr(x["name"]) for x in s.get("sections") or [])
        rows.append([str(i + 1), Paragraph(f"<b>{_esc(s['title'])}</b>", styles["Normal"]), s.get("key", ""), bpm,
                     f"{int(dur // 60)}:{int(dur % 60):02d}", f"{tc[0]:02d}:00:00:00",
                     Paragraph(f"<font size=8>{_esc(secs)}</font>", styles["Normal"])])
    rows.append(["", Paragraph("<b>Total</b>", styles["Normal"]), "", "", f"{int(total // 60)}:{int(total % 60):02d}", "", ""])
    t = Table(rows, colWidths=[0.3 * inch, 2.4 * inch, 0.5 * inch, 0.6 * inch, 0.6 * inch, 1.0 * inch, 2.0 * inch], repeatRows=1)
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.black), ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f0f0f0")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(t)
    if setlist.get("notes"):
        story += [Spacer(1, 12), Paragraph(_esc(setlist["notes"]).replace("\n", "<br/>"), styles["Normal"])]
    doc.build(story)
    return path


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _abbr(name: str) -> str:
    m = re.match(r"([A-Za-z]+)\s*(\d*)", name)
    if not m:
        return name
    word, num = m.groups()
    short = {"intro": "I", "verse": "V", "chorus": "C", "bridge": "B", "vamp": "Vp", "outro": "O", "pre": "PC",
             "prechorus": "PC", "tag": "T", "interlude": "Int", "ending": "E", "turnaround": "TA"}.get(word.lower(), word[:3])
    return short + num


# ---------------------------------------------------------------- ChordPro

def chordpro(song: dict) -> str:
    """One {start_of_*} block per section; chords placed inline before the lyric they fall on,
    or as a bar-by-bar chord line when the section has no lyrics."""
    meter = song.get("meter") or []
    out = [f"{{title: {song['title']}}}"]
    if song.get("artist"):
        out.append(f"{{artist: {song['artist']}}}")
    if song.get("key"):
        out.append(f"{{key: {song['key']}}}")
    out.append(f"{{tempo: {song['tempo_map'][0]['bpm']:g}}}")
    m0 = meter[0] if meter else {"num": 4, "den": 4}
    out.append(f"{{time: {m0['num']}/{m0['den']}}}")
    chords = sorted(song.get("chords") or [], key=lambda c: c["beat"])
    lyrics = sorted(song.get("lyrics") or [], key=lambda l: l["beat"])

    def chord_at(beat):
        c = None
        for ch in chords:
            if ch["beat"] <= beat + 1e-6:
                c = ch["chord"]
        return c
    for sec in song.get("sections") or []:
        a = bar_to_beat(meter, sec["start_bar"])
        e = bar_to_beat(meter, sec["start_bar"] + sec["bars"])
        kind = sec["name"].split()[0].lower()
        env = {"verse": "verse", "chorus": "chorus", "bridge": "bridge"}.get(kind)
        out.append("")
        out.append(f"{{start_of_{env}: {sec['name']}}}" if env else f"{{comment: {sec['name']}}}")
        lines = [l for l in lyrics if a - 1e-6 <= l["beat"] < e]
        if lines:
            for i, ln in enumerate(lines):
                nxt = lines[i + 1]["beat"] if i + 1 < len(lines) else e
                chs = [c for c in chords if ln["beat"] - 1e-6 <= c["beat"] < nxt]
                text = ln["text"]
                prefix = ""
                if not chs or chs[0]["beat"] > ln["beat"] + 1e-6:
                    first = chord_at(ln["beat"])
                    prefix = f"[{first}]" if first and first != "N.C." else ""
                # spread chords across the line in proportion to time
                words = text.split()
                if chs and words:
                    span = max(nxt - ln["beat"], 1e-6)
                    placed = {}
                    for c in chs:
                        wi = min(len(words) - 1, int((c["beat"] - ln["beat"]) / span * len(words)))
                        placed.setdefault(wi, c["chord"])
                    words = [f"[{placed[i]}]{w}" if i in placed else w for i, w in enumerate(words)]
                out.append(prefix + " ".join(words))
        else:
            bars = []
            for b in range(sec["bars"]):
                bb = bar_to_beat(meter, sec["start_bar"] + b)
                c = chord_at(bb + 1e-3) or "-"
                bars.append(c)
            out.append("| " + " | ".join(f"[{c}]" if c not in ("-", "N.C.") else c for c in bars) + " |")
        if env:
            out.append(f"{{end_of_{env}}}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- timed lyrics

def lyrics_lrc(song: dict) -> str:
    segs = tempo_segments(song)
    off = float(song.get("offset_sec", 0))
    out = [f"[ti:{song['title']}]"]
    if song.get("artist"):
        out.append(f"[ar:{song['artist']}]")
    for ln in sorted(song.get("lyrics") or [], key=lambda l: l["beat"]):
        t = off + beat_to_sec(segs, ln["beat"])
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{ln['text']}")
    return "\n".join(out) + "\n"


def lyrics_json(song: dict) -> dict:
    """Timed lyrics with section names, seconds from the start of the stem audio and from bar 1."""
    segs = tempo_segments(song)
    off = float(song.get("offset_sec", 0))
    meter = song.get("meter") or []
    secs = song.get("sections") or []

    def section_for(beat):
        name = ""
        for s in secs:
            if bar_to_beat(meter, s["start_bar"]) <= beat + 1e-6:
                name = s["name"]
        return name
    return {"title": song["title"], "artist": song.get("artist", ""), "key": song.get("key", ""),
            "lines": [{"text": l["text"], "section": section_for(l["beat"]), "beat": l["beat"],
                       "sec_from_bar1": round(beat_to_sec(segs, l["beat"]), 3),
                       "sec_in_audio": round(off + beat_to_sec(segs, l["beat"]), 3)}
                      for l in sorted(song.get("lyrics") or [], key=lambda l: l["beat"])]}


def place_lyrics(song: dict, text: str) -> list[dict]:
    """Untimed lyrics pasted by section. Lines under a heading that matches a section name are spread
    evenly over that section; '[Verse 1]' or 'Verse 1:' headings work. Lines with no heading are spread
    over the whole song. Timed lyrics from the Lyrics pass (phase two) replace this."""
    meter = song.get("meter") or []
    secs = {s["name"].lower(): s for s in song.get("sections") or []}
    blocks: list[tuple[str | None, list[str]]] = [(None, [])]
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        h = re.match(r"^\[([^\]]+)\]$", line) or re.match(r"^([A-Za-z][A-Za-z \-]*\d*):$", line) \
            or re.match(r"^([A-Za-z][A-Za-z \-]*\d*)$", line)
        name = h.group(1).strip().lower() if h else None
        if name in secs:
            blocks.append((name, []))
        elif h and (line.startswith("[") or line.endswith(":")):
            blocks.append((None, []))  # a heading with no matching section: drop the heading, keep its lines
        else:
            blocks[-1][1].append(line)
    out = []
    for name, lines in blocks:
        if not lines:
            continue
        if name:
            s = secs[name]
            a, e = bar_to_beat(meter, s["start_bar"]), bar_to_beat(meter, s["start_bar"] + s["bars"])
        else:
            a = 0.0
            last = max((x["start_bar"] + x["bars"] for x in secs.values()), default=16)
            e = bar_to_beat(meter, last)
        step = (e - a) / len(lines)
        for i, l in enumerate(lines):
            out.append({"beat": round(a + i * step, 3), "text": l})
    return sorted(out, key=lambda l: l["beat"])


# ---------------------------------------------------------------- Planning Center

PCO = "https://api.planningcenteronline.com/services/v2"


def pco_get(session, url, params=None):
    r = session.get(url, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


def pco_session(app_id: str, secret: str):
    import requests
    s = requests.Session()
    s.headers["Authorization"] = "Basic " + base64.b64encode(f"{app_id}:{secret}".encode()).decode()
    return s


def pco_upcoming_plans(session) -> list[dict]:
    plans = []
    for st in pco_get(session, f"{PCO}/service_types")["data"]:
        data = pco_get(session, f"{PCO}/service_types/{st['id']}/plans", {"filter": "future", "per_page": 10, "order": "sort_date"})
        for p in data["data"]:
            a = p["attributes"]
            plans.append({"service_type_id": st["id"], "service_type": st["attributes"]["name"], "plan_id": p["id"],
                          "title": a.get("title") or "", "dates": a.get("dates") or a.get("sort_date", "")})
    return plans


def pco_plan_songs(session, service_type_id: str, plan_id: str) -> list[dict]:
    data = pco_get(session, f"{PCO}/service_types/{service_type_id}/plans/{plan_id}/items",
                   {"include": "song,arrangement,key", "per_page": 100})
    inc = {(x["type"], x["id"]): x for x in data.get("included", [])}
    out = []
    for it in data["data"]:
        a = it["attributes"]
        if a.get("item_type") != "song":
            continue
        rel = it.get("relationships", {})

        def get(kind):
            d = (rel.get(kind) or {}).get("data")
            return inc.get((d["type"], d["id"]), {}).get("attributes", {}) if d else {}
        song, arr, key = get("song"), get("arrangement"), get("key")
        out.append({"title": song.get("title") or a.get("title"), "author": song.get("author", ""),
                    "arrangement": arr.get("name", ""), "bpm": arr.get("bpm"),
                    "key": key.get("starting_key") or a.get("key_name") or "", "sequence": arr.get("sequence") or []})
    return out


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


def match_songs(lib, titles: list[str]) -> list[dict]:
    """Match plan titles to library songs: exact normalized title, then containment."""
    songs = lib.list_songs()
    out = []
    for t in titles:
        n = _norm(t)
        hit = next((s for s in songs if _norm(s["title"]) == n), None) or \
            next((s for s in songs if n and (n in _norm(s["title"]) or _norm(s["title"]) in n)), None)
        out.append({"title": t, "song_id": hit["id"] if hit else None, "matched": hit["title"] if hit else None})
    return out


# ---------------------------------------------------------------- cloud links

AUDIO_EXT = {".wav", ".aif", ".aiff", ".mp3", ".flac", ".m4a"}


def direct_url(link: str) -> str:
    link = link.strip()
    if "dropbox.com" in link:
        link = re.sub(r"([?&])dl=0", r"\1dl=1", link)
        if "dl=1" not in link:
            link += ("&" if "?" in link else "?") + "dl=1"
        return link
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?.*id=)([A-Za-z0-9_-]+)", link)
    if m:
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    if "drive.google.com/drive/folders" in link:
        raise ValueError("Google Drive folder links can't be downloaded without signing in to Google. "
                         "Zip the stems in Drive (right-click > Download) or share the zip file link instead.")
    if "1drv.ms" in link or "onedrive.live.com" in link:
        return "https://api.onedrive.com/v1.0/shares/u!" + base64.urlsafe_b64encode(link.encode()).decode().rstrip("=") + "/root/content"
    return link


def fetch_stems(link: str, dest: Path, session=None) -> list[Path]:
    """Download a shared file or folder (zip) and return the audio files extracted into dest."""
    import requests
    s = session or requests.Session()
    url = direct_url(link)
    dest.mkdir(parents=True, exist_ok=True)
    with s.get(url, stream=True, timeout=60, allow_redirects=True) as r:
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "text/html" in ctype:
            raise ValueError("The link returned a web page instead of a file. Check that it is shared as 'anyone with the link'.")
        name = _filename(r.headers.get("content-disposition", "")) or Path(url.split("?")[0]).name or "download"
        tmp = dest / (name + ".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    out = []
    if zipfile.is_zipfile(tmp):
        with zipfile.ZipFile(tmp) as z:
            for info in z.infolist():
                p = Path(info.filename)
                if info.is_dir() or p.name.startswith(("._", ".")) or "__MACOSX" in p.parts or p.suffix.lower() not in AUDIO_EXT:
                    continue
                target = dest / p.name
                with z.open(info) as src, open(target, "wb") as dst:
                    dst.write(src.read())
                out.append(target)
        tmp.unlink()
    else:
        final = dest / name
        tmp.rename(final)
        if final.suffix.lower() in AUDIO_EXT:
            out.append(final)
    return sorted(out)


def _filename(cd: str) -> str | None:
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
    if not m:
        return None
    from urllib.parse import unquote
    return Path(unquote(m.group(1))).name
