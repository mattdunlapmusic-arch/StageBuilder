import io, sys, json, zipfile, warnings, shutil
warnings.filterwarnings("ignore")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, soundfile as sf
from stagebuilder import extras, render
from stagebuilder.store import Library


class Resp:
    def __init__(self, body=b"", headers=None, js=None):
        self.body, self.headers, self._js = body, headers or {}, js
    def raise_for_status(self): pass
    def json(self): return self._js
    def iter_content(self, n): yield self.body
    def __enter__(self): return self
    def __exit__(self, *a): pass


class FakeSession:
    def __init__(self, routes): self.routes, self.calls = routes, []
    def get(self, url, **kw):
        self.calls.append(url)
        for k, v in self.routes.items():
            if k in url:
                return v
        raise AssertionError("unexpected " + url)


def test_pco():
    lib = Library("/tmp/sb_extras/lib")
    for t in ("Total Praise", "Way Maker", "Goodness of God"):
        lib.new_song(t)
    s = FakeSession({
        "/service_types/77/plans/900/items": Resp(js={"data": [
            {"attributes": {"item_type": "header", "title": "Worship"}},
            {"attributes": {"item_type": "song", "title": "Way Maker"}, "relationships": {"song": {"data": {"type": "Song", "id": "1"}}, "key": {"data": {"type": "Key", "id": "k1"}}}},
            {"attributes": {"item_type": "song", "title": "total praise (live)"}, "relationships": {"song": {"data": {"type": "Song", "id": "2"}}}},
            {"attributes": {"item_type": "song", "title": "Brand New Song"}, "relationships": {}}],
            "included": [{"type": "Song", "id": "1", "attributes": {"title": "Way Maker"}}, {"type": "Song", "id": "2", "attributes": {"title": "Total Praise (Live)"}},
                         {"type": "Key", "id": "k1", "attributes": {"starting_key": "E"}}]}),
        "/service_types/77/plans": Resp(js={"data": [{"id": "900", "attributes": {"title": "Sunday", "dates": "November 30, 2026"}}]}),
        "/service_types": Resp(js={"data": [{"id": "77", "attributes": {"name": "Main Service"}}]}),
    })
    plans = extras.pco_upcoming_plans(s); print("plans", plans)
    items = extras.pco_plan_songs(s, "77", "900"); print("items", [(i["title"], i["key"]) for i in items])
    m = extras.match_songs(lib, [i["title"] for i in items]); print("matches", [(x["title"], x["matched"]) for x in m])
    assert [x["matched"] for x in m] == ["Way Maker", "Total Praise", None]


def test_links():
    assert extras.direct_url("https://www.dropbox.com/scl/fo/abc/xyz?rlkey=q&dl=0").endswith("dl=1")
    assert "id=1AbC_d-9" in extras.direct_url("https://drive.google.com/file/d/1AbC_d-9/view?usp=sharing")
    try:
        extras.direct_url("https://drive.google.com/drive/folders/xyz"); raise AssertionError
    except ValueError as e:
        print("drive folder:", e)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Song/Kick.wav", b"RIFFdata"); z.writestr("__MACOSX/Song/._Kick.wav", b"x"); z.writestr("Song/readme.txt", b"hi")
    s = FakeSession({"dropbox.com": Resp(buf.getvalue(), {"content-type": "application/zip", "content-disposition": 'attachment; filename="Song.zip"'})})
    out = extras.fetch_stems("https://www.dropbox.com/scl/fo/abc?dl=0", Path("/tmp/sb_extras/dl"), s)
    print("fetched", [p.name for p in out], s.calls); assert [p.name for p in out] == ["Kick.wav"]
    s = FakeSession({"dropbox.com": Resp(b"<html>", {"content-type": "text/html"})})
    try:
        extras.fetch_stems("https://www.dropbox.com/x?dl=0", Path("/tmp/sb_extras/dl2"), s); raise AssertionError
    except ValueError as e:
        print("html page:", e)


def test_click_on_kick():
    """Render the click for the synthetic song and confirm every downbeat click lands on a kick."""
    from tests.synth_song import build
    truth = build(Path("/tmp/sb_extras/song"), bpm=92.0, lead_silence=1.3)
    song = {"title": "t", "tempo_map": [{"bar": 0, "bpm": 92.0}], "meter": [{"bar": 0, "num": 4, "den": 4}],
            "offset_sec": 1.3, "duration_sec": truth["duration"], "sections": [{"name": "Intro", "start_bar": 0, "bars": 40}], "count_in_bars": 2}
    st = Library("/tmp/sb_extras/lib").settings()
    sr = 48000
    click = render.render_click(song, st, sr)
    loud = np.nonzero(np.abs(click) > 0.3)[0]
    starts = loud[np.r_[True, np.diff(loud) > int(0.05 * sr)]]  # first loud sample after 50 ms of quiet
    ticks = starts / sr
    assert abs(len(ticks) - (2 + 42) * 4) <= 4, len(ticks)
    ci_sec = 2 * 4 * 60 / 92
    # click times mapped into stem time
    stem_t = ticks - ci_sec + 1.3
    drums, dsr = sf.read("/tmp/sb_extras/song/Drums.wav", dtype="float32")
    env = np.abs(drums[:, 0])
    errs = []
    for t in stem_t[(stem_t > 1.3 + 4 * 4 * 60 / 92) & (stem_t < truth["duration"] - 5)]:  # bars with drums
        i = int(t * dsr); w = env[i - int(0.02 * dsr): i + int(0.02 * dsr)]
        if not (w > 0.05).any():
            continue
        onset = np.argmax(w > 0.05) - int(0.02 * dsr)
        errs.append(onset / dsr * 1000)
    print(f"click vs drum hits: {len(errs)} checked, max error {max(abs(e) for e in errs):.2f} ms")
    assert max(abs(e) for e in errs) < 1.0
    cues = render.cue_events(song, st); print("cue events", [(round(t, 2), x) for t, x in cues][:7])


if __name__ == "__main__":
    shutil.rmtree("/tmp/sb_extras", ignore_errors=True)
    test_pco(); test_links(); test_click_on_kick(); print("OK")
