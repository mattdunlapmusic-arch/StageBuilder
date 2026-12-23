# StageBuilder

StageBuilder turns a folder of song stems into a show-ready Ableton Live set, with a click, spoken cues, timecode, locators and patch changes already in place. It runs locally on a Mac: a Python (FastAPI) backend, a plain JavaScript interface, and a charts page that iPads on the same network can follow.

I built it for live playback as a working music director, with AI coding assistants as part of the workflow.

## What it does

- **Analyzes stems:** tempo, meter, downbeat, key, sections and chords, all editable on a timeline
- **Handles live drummers:** tracks kick and snare to build a bar-by-bar beat map when a recording drifts
- **Exports a real `.als` file:** warped stems, click, cues, linear timecode, section clips and MIDI patch changes
- **Reads edits back:** change the arrangement in Live, then re-import the `.als` to update the song
- **Prints and shares charts:** setlist PDF, ChordPro and live charts that follow MIDI clock
- **Imports setlists** from Planning Center using your own access token

## Where to look in the code

| File | What it covers |
| --- | --- |
| `stagebuilder/analysis.py` | Beat tracking, tempo following, key, chords, sections |
| `stagebuilder/als.py` | Ableton Live set export, routing and re-import |
| `stagebuilder/dsp.py`, `ltc.py`, `render.py` | Audio measurement, SMPTE timecode, click and cue rendering |
| `stagebuilder/sync.py` | MIDI clock and song position, for charts that follow Live |
| `stagebuilder/server.py`, `store.py` | HTTP API, local library, version history |
| `stagebuilder/static/` | Interface and iPad charts page |

## Problems worth reading about

- **Open hi-hats fooled the beat tracker.** On disco grooves it locked onto the "and" instead of the beat. Tracking kick and snare only, then smoothing over 4-bar windows, fixed it. See `follow_tempo()` and `tests/test_tempo_follow.py`.
- **Valid XML was not a valid Live set.** Live 12 rejects elements that have both a `Value` attribute and children. The export test now enforces that rule.
- **Hard-linked stems put originals at risk.** Editing a sample in Live could have changed the source file. Exports now use independent copies.
- **Routing broke on export.** Live stores routes by track ID and export renumbers tracks, so every route is remapped.

## Run it

Needs macOS and Python 3.10 or newer. Double-click `StageBuilder.command`, or:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m stagebuilder.server --open
```

It opens at http://127.0.0.1:8765. Songs live in `~/StageBuilder Library`, and imported stems are copied there. `build_app.command` builds a standalone Mac app for Apple silicon.

## Tests

```bash
.venv/bin/pip install httpx
tests/run_all.sh
```

Seven suites run on synthetic songs with known answers. They cover analysis, tempo following, export and re-import, click timing, timecode, the HTTP API and network access rules. No recordings are included or needed.

## Limits

- Section names are guesses and often need a rename. Mid-song meter changes are not detected.
- Spoken cues use the macOS voice. Other systems get tones instead.
- Planning Center credentials are saved in plain text in your local library's `settings.json`, never in this repo.
- Other devices on the network can open the charts only. Editing works only on the host Mac.

## Your own Live template

Save a Live 12 set as `stagebuilder/templates/user_template.als` with tracks named `CLICK`, `CUES`, `LTC`, `Drums`, `Bass` and so on. Exports reuse your routing, colors and devices. Git ignores this file because Live sets store personal file paths.

## Credits

Third-party template files are listed in `stagebuilder/templates/NOTICE.txt`. Not affiliated with or endorsed by Ableton or Planning Center.
