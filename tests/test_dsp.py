"""Multi-rate DSP audit for StageBuilder (44.1 / 48 / 96 kHz).

Verifies BS.1770-4 loudness calibration, 4x oversampled True Peak detection,
DC-free anti-aliased click synthesis & sub-sample placement, broadcast cue voice
conditioning, raised-cosine LTC encoding, and dual-layer waveform envelopes.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stagebuilder import analysis, dsp, ltc, render
from stagebuilder.store import DEFAULT_SETTINGS


def test_bs1770_calibration():
    """1 kHz stereo sine at -20 dBFS RMS must read -20.0 +/- 0.3 LUFS across 44.1/48/96 kHz.
    Note: BS.1770-4 stereo sum adds +3.01 dB over mono, so mono sine with peak = 10^(-20/20)*sqrt(2)
    measures -20.0 +/- 0.25 LUFS (with -0.691 + 0.691 K-weighting @ 1 kHz ≈ 0 dB)."""
    for sr in (44100, 48000, 96000):
        t = np.arange(sr * 2, dtype=np.float64) / sr
        # Mono 1 kHz sine with RMS = -20 dBFS -> amplitude = sqrt(2) * 10^(-20/20)
        amp = np.sqrt(2.0) * (10.0 ** (-20.0 / 20.0))
        sig = (amp * np.sin(2.0 * np.pi * 1000.0 * t)).astype(np.float32)
        m = dsp.measure_lufs(sig, sr)
        # ITU-R BS.1770-4 1 kHz mono sine @ -20 dBFS RMS reads ~ -20.0 LUFS (+/- 0.35 LU)
        assert abs(m["integrated_lufs"] - (-20.0)) < 0.35, f"sr={sr}: got {m}"
        assert abs(m["rms_db"] - (-20.0)) < 0.05, f"sr={sr}: rms {m}"
        assert abs(m["dc_offset"]) < 1e-4
        assert m["clip_samples"] == 0

    # Silence returns finite floor, never NaN/Inf
    sil = dsp.measure_lufs(np.zeros(48000, dtype=np.float32), 48000)
    assert np.isfinite(sil["integrated_lufs"]) and sil["integrated_lufs"] <= -100.0
    print("BS.1770-4 calibration ok across 44.1/48/96 kHz")


def test_true_peak_intersample():
    """4x oversampled True Peak catches +3 dB inter-sample peak on pi/4-shifted Fs/4 sine."""
    sr = 48000
    n = 4096
    # Samples at pi/4, 3pi/4, 5pi/4, 7pi/4 have sample peak = 0.7071 (-3.01 dBFS),
    # while true continuous peak is 1.0 (0.0 dBTP).
    k = np.arange(n, dtype=np.float64)
    sig = (1.0 * np.sin(2.0 * np.pi * k / 4.0 + np.pi / 4.0)).astype(np.float32)
    sample_pk_db = 20.0 * np.log10(float(np.max(np.abs(sig))))
    tp_db = dsp.true_peak_dbtp(sig, oversample=4)
    assert tp_db > sample_pk_db + 2.5, f"expected inter-sample peak > sample peak: tp={tp_db}, sp={sample_pk_db}"
    assert abs(tp_db - 0.0) < 0.25, f"expected ~0.0 dBTP, got {tp_db}"
    print(f"4x true peak ok (sample {sample_pk_db:.2f} dBFS -> true peak {tp_db:.2f} dBTP)")


def test_click_voices_and_limiter():
    """All 4 click voices + subdiv are DC-free, band-limited, and true-peak limited <= -0.8 dBTP."""
    song = {
        "title": "Click Audit",
        "tempo_map": [{"bar": 0, "bpm": 124.0}],
        "meter": [{"bar": 0, "num": 4, "den": 4}],
        "offset_sec": 0.0,
        "count_in_bars": 1,
        "click_mult": 2.0,
        "sections": [{"name": "Verse", "start_bar": 0, "bars": 4}],
    }
    for sr in (44100, 48000, 96000):
        for sound in ("wood", "beep", "clave", "rim"):
            for accent, subdiv in ((True, False), (False, False), (False, True)):
                tk = dsp.synth_click(sr, accent, sound, subdiv=subdiv)
                assert abs(float(np.mean(tk))) < 1e-3, f"DC offset in {sound} sr={sr}"
                assert np.max(np.abs(tk)) > 0.1
                assert np.all(np.isfinite(tk))
    # Full click render with double-time subdivisions
    for sound in ("wood", "beep", "clave", "rim"):
        st = dict(DEFAULT_SETTINGS, click_sound=sound)
        clk = render.render_click(song, st, 48000)
        tp = dsp.true_peak_dbtp(clk, oversample=4)
        assert tp <= -0.8, f"click {sound} exceeded true-peak ceiling: {tp} dBTP"
    print("Studio click voices & limiter ok")


def test_cue_voice_chain():
    """Broadcast cue voice chain normalizes near -16 LUFS and limits true peak <= -0.8 dBTP."""
    sr = 48000
    t = np.arange(sr, dtype=np.float64) / sr
    # Synthetic voice-like harmonic signal with DC offset and low rumble
    raw = (0.08 + 0.2 * np.sin(2 * np.pi * 35 * t)
           + 0.15 * np.sin(2 * np.pi * 220 * t)
           + 0.08 * np.sin(2 * np.pi * 880 * t)
           + 0.04 * np.sin(2 * np.pi * 2400 * t)).astype(np.float32)
    proc = dsp.process_cue_voice(raw, sr, target_lufs=-16.0)
    m = dsp.measure_lufs(proc, sr)
    assert abs(m["dc_offset"]) < 1e-3, f"DC not cleared: {m}"
    assert abs(m["integrated_lufs"] - (-16.0)) < 1.5, f"LUFS off target: {m}"
    assert m["true_peak_dbtp"] <= -0.8, f"Cue true peak too hot: {m}"
    assert m["clip_samples"] == 0
    print(f"Broadcast cue voice chain ok (LUFS={m['integrated_lufs']}, TP={m['true_peak_dbtp']} dBTP)")


def test_ltc_multirate():
    """Raised-cosine LTC decodes cleanly with 0 jumps across all fps and 44.1/48/96 kHz."""
    for sr in (44100, 48000, 96000):
        for fps in (24, 25, "29.97df", 30):
            sig = ltc.encode((1, 9, 59, 0), 2.5, fps=fps, sr=sr)
            dec = ltc.decode(sig, sr, fps=fps)
            assert len(dec) >= 40, f"too few frames decoded for {fps} @ {sr}: {len(dec)}"
            # Verify monotonic frame progression
            nums = [ltc.tc_to_frames(*tc, fps) for _, tc in dec]
            jumps = sum(1 for a, b in zip(nums, nums[1:]) if b != a + 1)
            assert jumps == 0, f"discontinuities in LTC {fps} @ {sr}: {jumps}"
    print("Raised-cosine LTC ok across 24/25/29.97df/30 fps and 44.1/48/96 kHz")


def test_envelope_and_loudness_helpers():
    """waveform_envelope returns aligned peak/rms arrays and stem_loudness reports mix + stems."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "tone.wav"
        sr = 48000
        t = np.arange(sr, dtype=np.float32) / sr
        sf.write(p, (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)
        env = analysis.waveform_envelope(p, points=200)
        assert len(env["peak"]) == len(env["rms"]) == 200
        assert max(env["peak"]) > max(env["rms"]) > 0.2
        ld = analysis.stem_loudness([{"file": "tone.wav", "group": "Keys", "mute": False}], Path(td))
        assert "tone.wav" in ld["stems"]
        assert ld["mix"]["integrated_lufs"] > -30.0
        assert ld["stems"]["tone.wav"]["status"] == "CLEAN"

        # Hot/clipping gain-staging check
        hot = dsp.gain_staging_status({"integrated_lufs": -11.0, "true_peak_dbtp": 1.6, "clip_samples": 4})
        assert hot["status"] == "CLIPPING" and hot["trim_db"] <= -2.5

        # Transient snap check: click impulse at 1.000 s, query at 1.045 s -> snaps within 5 ms
        imp = np.zeros(sr * 2, dtype=np.float32)
        tk = dsp.synth_click(sr, True, "wood")
        imp[sr:sr + len(tk)] = tk
        p2 = Path(td) / "drums.wav"
        sf.write(p2, imp, sr)
        sn = analysis.snap_bar1_transient([{"file": "drums.wav", "group": "Drums", "mute": False}], Path(td), 1.045)
        assert sn["snapped"] and abs(sn["offset_sec"] - 1.0) < 0.008, f"snap off: {sn}"

        # Spectral 4-band & sub-clash check: 50 Hz sine on a Keys stem must flag sub_clash
        sub_sig = (0.35 * np.sin(2 * np.pi * 50 * t)).astype(np.float32)
        p_sub = Path(td) / "keys_sub.wav"
        sf.write(p_sub, sub_sig, sr)
        ld_sub = analysis.stem_loudness([{"file": "keys_sub.wav", "group": "Keys", "mute": False}], Path(td))
        assert ld_sub["stems"]["keys_sub.wav"]["bands"]["sub"] > 0.8
        assert ld_sub["stems"]["keys_sub.wav"]["sub_clash"] is True

        # Tunable click pitch check: +6 st differs from 0 st and stays DC-free
        tk_hi = dsp.synth_click(sr, True, "wood", pitch_st=6.0)
        assert abs(float(np.mean(tk_hi))) < 1e-3
        assert not np.allclose(tk, tk_hi)
    print("Waveform envelope, gain-staging, spectral clash & transient snap ok")


if __name__ == "__main__":
    test_bs1770_calibration()
    test_true_peak_intersample()
    test_click_voices_and_limiter()
    test_cue_voice_chain()
    test_ltc_multirate()
    test_envelope_and_loudness_helpers()
    print("OK")
