"""Studio DSP utilities for StageBuilder: BS.1770-4 loudness & true-peak metering,
DC-free anti-aliased click synthesis, broadcast voice conditioning, and true-peak limiting.

All filters are derived analytically for arbitrary sample rates (44.1 / 48 / 96 kHz)
in double precision so measurements and renders stay consistent across rates.
"""
from __future__ import annotations

from math import pi, tan
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, resample_poly, sosfilt

FLOOR_DB = -120.0


# ---------------- ITU-R BS.1770-4 K-weighting ----------------

def _k_weighting_sos(sr: int) -> np.ndarray:
    """Return 2-section SOS array for ITU-R BS.1770-4 K-weighting at sample rate `sr`.

    Stage 1: Head-acoustics high-shelf (+4 dB above ~1.68 kHz).
    Stage 2: Revised Low-frequency B-weighting (RLB) 2nd-order high-pass (~38.13 Hz).
    Computed from the analog prototypes via exact bilinear transform so 44.1, 48, and
    96 kHz all match the BS.1770-4 frequency response within +/- 0.1 dB.
    """
    fs = float(sr)

    # Stage 1: pre-filter high-shelf (ITU-R BS.1770-4 Annex 1 prototype)
    db = 3.999843853973347
    f0 = 1681.974450955533
    Q = 0.7071752369554196
    K = tan(pi * f0 / fs)
    Vh = 10.0 ** (db / 20.0)
    Vb = Vh ** 0.4996667741545416
    a0 = 1.0 + K / Q + K * K
    b0_1 = (Vh + Vb * K / Q + K * K) / a0
    b1_1 = 2.0 * (K * K - Vh) / a0
    b2_1 = (Vh - Vb * K / Q + K * K) / a0
    a1_1 = 2.0 * (K * K - 1.0) / a0
    a2_1 = (1.0 - K / Q + K * K) / a0

    # Stage 2: RLB high-pass (ITU-R BS.1770-4 Annex 1 prototype)
    f0_2 = 38.13547087602444
    Q_2 = 0.5003270373238773
    K2 = tan(pi * f0_2 / fs)
    d0 = 1.0 + K2 / Q_2 + K2 * K2
    b0_2 = 1.0 / d0
    b1_2 = -2.0 / d0
    b2_2 = 1.0 / d0
    a1_2 = 2.0 * (K2 * K2 - 1.0) / d0
    a2_2 = (1.0 - K2 / Q_2 + K2 * K2) / d0

    return np.array([
        [b0_1, b1_1, b2_1, 1.0, a1_1, a2_1],
        [b0_2, b1_2, b2_2, 1.0, a1_2, a2_2],
    ], dtype=np.float64)


def k_weight(x: np.ndarray, sr: int) -> np.ndarray:
    """Apply BS.1770-4 K-weighting along axis 0 (samples) for mono or multi-channel audio."""
    arr = np.asarray(x, dtype=np.float64)
    if arr.size == 0:
        return arr
    sos = _k_weighting_sos(sr)
    return sosfilt(sos, arr, axis=0)


def _as_2d(x: np.ndarray) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        return arr[:, None]
    return arr


def true_peak_dbtp(x: np.ndarray, oversample: int = 4) -> float:
    """4x polyphase-oversampled True Peak in dBTP (ITU-R BS.1770-4 Annex 2)."""
    arr = _as_2d(x)
    if arr.size == 0:
        return FLOOR_DB
    if oversample > 1 and arr.shape[0] >= 8:
        up = resample_poly(arr, oversample, 1, axis=0)
        peak = float(np.max(np.abs(up)))
    else:
        peak = float(np.max(np.abs(arr)))
    if peak <= 1e-12:
        return FLOOR_DB
    return round(float(20.0 * np.log10(peak)), 2)


def measure_lufs(x: np.ndarray, sr: int) -> dict:
    """Measure BS.1770-4 integrated LUFS, short-term max LUFS, 4x True Peak, RMS, crest, DC, clips."""
    arr = _as_2d(x)
    n, ch = arr.shape
    if n == 0:
        return {
            "integrated_lufs": FLOOR_DB,
            "short_term_max_lufs": FLOOR_DB,
            "true_peak_dbtp": FLOOR_DB,
            "rms_db": FLOOR_DB,
            "crest_db": 0.0,
            "dc_offset": 0.0,
            "clip_samples": 0,
        }

    # Basic time-domain diagnostics
    dc_offset = float(np.mean(arr))
    clip_samples = int(np.sum(np.abs(arr) >= 0.9999))
    rms_lin = float(np.sqrt(np.mean(arr * arr)))
    rms_db = float(20.0 * np.log10(rms_lin)) if rms_lin > 1e-12 else FLOOR_DB
    tp_db = true_peak_dbtp(arr, oversample=4)
    crest_db = max(0.0, tp_db - rms_db) if rms_db > FLOOR_DB + 1 else 0.0

    # K-weighted channel energies (BS.1770 channel weights: 1.0 for L/R/C, 1.41 for Ls/Rs)
    kw = k_weight(arr, sr)
    weights = np.ones(ch, dtype=np.float64)
    if ch >= 5:
        weights[3] = 0.0  # LFE excluded
        weights[4:] = 1.41
    # Weighted sum of squared samples per frame
    energy = np.sum((kw * kw) * weights[None, :], axis=1)

    # 400 ms gating blocks with 75% overlap (100 ms step)
    win = max(1, int(round(0.4 * sr)))
    hop = max(1, int(round(0.1 * sr)))
    if n < win:
        mean_e = float(np.mean(energy))
        int_lufs = float(-0.691 + 10.0 * np.log10(mean_e)) if mean_e > 1e-12 else FLOOR_DB
        st_max = int_lufs
    else:
        cs = np.concatenate([[0.0], np.cumsum(energy)])
        starts = np.arange(0, n - win + 1, hop)
        block_e = (cs[starts + win] - cs[starts]) / win
        with np.errstate(divide="ignore"):
            block_lufs = np.where(block_e > 1e-12, -0.691 + 10.0 * np.log10(block_e), FLOOR_DB)

        # Absolute gate: -70 LUFS
        abs_mask = block_lufs > -70.0
        if not np.any(abs_mask):
            int_lufs = FLOOR_DB
        else:
            ungated_e = float(np.mean(block_e[abs_mask]))
            rel_thresh = (-0.691 + 10.0 * np.log10(ungated_e)) - 10.0
            rel_mask = abs_mask & (block_lufs > rel_thresh)
            if np.any(rel_mask):
                gated_e = float(np.mean(block_e[rel_mask]))
                int_lufs = float(-0.691 + 10.0 * np.log10(gated_e)) if gated_e > 1e-12 else FLOOR_DB
            else:
                int_lufs = FLOOR_DB

        # Short-term max (3.0 s window, 100 ms step)
        st_win = max(1, int(round(3.0 * sr)))
        if n >= st_win:
            st_starts = np.arange(0, n - st_win + 1, hop)
            st_e = (cs[st_starts + st_win] - cs[st_starts]) / st_win
            max_e = float(np.max(st_e))
            st_max = float(-0.691 + 10.0 * np.log10(max_e)) if max_e > 1e-12 else FLOOR_DB
        else:
            st_max = int_lufs

    return {
        "integrated_lufs": round(max(FLOOR_DB, int_lufs), 2),
        "short_term_max_lufs": round(max(FLOOR_DB, st_max), 2),
        "true_peak_dbtp": round(max(FLOOR_DB, tp_db), 2),
        "rms_db": round(max(FLOOR_DB, rms_db), 2),
        "crest_db": round(crest_db, 2),
        "dc_offset": round(dc_offset, 6),
        "clip_samples": clip_samples,
    }


def measure_file(path: Path) -> dict:
    """Measure BS.1770-4 loudness & true peak of an audio file on disk."""
    x, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return measure_lufs(x, sr)


def spectral_bands(x: np.ndarray, sr: int) -> dict:
    """Compute normalized 4-band spectral energy profile (sub, low, mid, air) via Welch/FFT.

    Bands:
      - sub:  20–80 Hz
      - low:  80–300 Hz
      - mid:  300–3000 Hz
      - air:  3000–16000 Hz
    Returns fractional energies in [0, 1] summing to ~1.0, plus `sub_ratio` for clash checks.
    """
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    if arr.size < 256:
        return {"sub": 0.0, "low": 0.0, "mid": 0.0, "air": 0.0}
    # Sample up to 60s from the middle of the stem for fast, representative FFT averaging
    max_s = min(len(arr), sr * 60)
    start = max(0, (len(arr) - max_s) // 2)
    seg = arr[start:start + max_s]
    nfft = 4096
    hop = 2048
    if len(seg) < nfft:
        seg = np.pad(seg, (0, nfft - len(seg)))
    win = np.hanning(nfft)
    n_frames = max(1, (len(seg) - nfft) // hop + 1)
    # Cap at 64 evenly spaced frames for O(1) speed on long stems
    idxs = np.linspace(0, max(0, len(seg) - nfft), min(64, n_frames), dtype=int)
    psd = np.zeros(nfft // 2 + 1, dtype=np.float64)
    for i in idxs:
        spec = np.fft.rfft(seg[i:i + nfft] * win)
        psd += (spec.real * spec.real + spec.imag * spec.imag)
    freqs = np.fft.rfftfreq(nfft, 1.0 / float(sr))

    def band_e(lo, hi):
        m = (freqs >= lo) & (freqs < hi)
        return float(np.sum(psd[m])) if np.any(m) else 0.0

    e_sub = band_e(20.0, 80.0)
    e_low = band_e(80.0, 300.0)
    e_mid = band_e(300.0, 3000.0)
    e_air = band_e(3000.0, min(16000.0, sr * 0.48))
    tot = e_sub + e_low + e_mid + e_air
    if tot <= 1e-18:
        return {"sub": 0.0, "low": 0.0, "mid": 0.0, "air": 0.0}
    return {
        "sub": round(e_sub / tot, 3),
        "low": round(e_low / tot, 3),
        "mid": round(e_mid / tot, 3),
        "air": round(e_air / tot, 3),
    }


def gain_staging_status(metrics: dict, target_lufs: float = -14.0, ceiling_dbtp: float = -1.0) -> dict:
    """Compute headroom status and recommended gain trim (dB) for a stem or mix."""
    tp = float(metrics.get("true_peak_dbtp", FLOOR_DB))
    lufs = float(metrics.get("integrated_lufs", FLOOR_DB))
    clips = int(metrics.get("clip_samples", 0))
    if lufs <= FLOOR_DB + 10.0:
        return {"status": "SILENT", "trim_db": 0.0, "headroom_db": 0.0}
    headroom = round(ceiling_dbtp - tp, 2)
    if clips > 0 or tp > 0.0:
        status = "CLIPPING"
    elif tp > ceiling_dbtp:
        status = "HOT"
    else:
        status = "CLEAN"
    # Trim needed to guarantee ceiling_dbtp without pushing louder than target_lufs
    trim_tp = ceiling_dbtp - tp
    trim_lufs = target_lufs - lufs
    trim = min(trim_tp, max(-12.0, trim_lufs)) if tp > ceiling_dbtp else 0.0
    return {"status": status, "trim_db": round(trim, 1), "headroom_db": headroom}


# ---------------- Studio True-Peak Limiter & Voice Chain ----------------

def limit_true_peak(x: np.ndarray, sr: int, ceiling_db: float = -1.0) -> np.ndarray:
    """Smooth soft-knee lookahead true-peak limiter.

    Guarantees output 4x oversampled true peak stays <= ceiling_db (within ~0.05 dB)
    without harsh hard-clipping artifacts.
    """
    arr = np.asarray(x, dtype=np.float64)
    if arr.size == 0:
        return arr.astype(np.float32)
    mono = arr.ndim == 1
    sig = arr[:, None] if mono else arr.copy()
    ceiling = 10.0 ** (ceiling_db / 20.0)

    # First check if limiting is even needed via 4x true peak
    tp_db = true_peak_dbtp(sig, oversample=4)
    if tp_db <= ceiling_db:
        return (sig[:, 0] if mono else sig).astype(np.float32)

    # Compute oversampled peak envelope mapped back to base rate
    up = resample_poly(sig, 4, 1, axis=0)
    up_abs = np.max(np.abs(up), axis=1)
    n = sig.shape[0]
    pad = (-len(up_abs)) % 4
    if pad:
        up_abs = np.pad(up_abs, (0, pad))
    env = np.max(up_abs.reshape(-1, 4), axis=1)[:n]

    # Lookahead peak hold (~2.5 ms) + smooth release (~45 ms)
    la = max(1, int(round(0.0025 * sr)))
    # Fast sliding max for lookahead
    if la > 1 and n > la:
        from scipy.ndimage import maximum_filter1d
        env = maximum_filter1d(env, size=la * 2 + 1, mode="nearest")

    # Release smoothing
    rel_coeff = float(np.exp(-1.0 / max(1.0, 0.045 * sr)))
    held = np.empty_like(env)
    cur = 0.0
    for i in range(n):
        v = env[i]
        cur = v if v > cur else cur * rel_coeff + v * (1.0 - rel_coeff)
        held[i] = cur

    # Gain computer with gentle ceiling margin (0.15 dB) so oversampled peaks stay under ceiling
    target = ceiling * (10.0 ** (-0.15 / 20.0))
    gain = np.where(held > target, target / np.maximum(held, 1e-12), 1.0)
    # Short smoothing on gain to prevent zippering
    sm = max(1, int(round(0.001 * sr)))
    if sm > 1:
        k = np.hanning(sm * 2 + 1)
        k /= k.sum()
        gain = np.convolve(gain, k, mode="same")
        gain = np.minimum(gain, np.where(env > ceiling, ceiling / np.maximum(env, 1e-12), 1.0))

    out = sig * gain[:, None]

    # Final safety trim if any inter-sample overshoot remains
    final_tp = true_peak_dbtp(out, oversample=4)
    if final_tp > ceiling_db:
        out *= 10.0 ** ((ceiling_db - final_tp - 0.05) / 20.0)

    return (out[:, 0] if mono else out).astype(np.float32)


def _peaking_eq_sos(sr: int, freq: float, q: float, gain_db: float) -> np.ndarray:
    """Audio EQ Cookbook peaking filter in double-precision SOS format."""
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * pi * freq / float(sr)
    alpha = np.sin(w0) / (2.0 * q)
    cw = np.cos(w0)
    b0 = 1.0 + alpha * A
    b1 = -2.0 * cw
    b2 = 1.0 - alpha * A
    a0 = 1.0 + alpha / A
    a1 = -2.0 * cw
    a2 = 1.0 - alpha / A
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def process_cue_voice(x: np.ndarray, sr: int, target_lufs: float = -16.0) -> np.ndarray:
    """Broadcast voice conditioning chain for spoken stage cues:
    1. 100 Hz 2nd-order HPF (clears stage low-end mud & DC)
    2. +2.5 dB presence bell at 3.2 kHz (Q=1.1) for in-ear intelligibility
    3. Gentle soft-knee leveling compressor (3:1 above -18 dBFS)
    4. BS.1770-4 integrated LUFS normalization to `target_lufs`
    5. True-peak limiter at -1.0 dBTP
    """
    sig = np.asarray(x, dtype=np.float64)
    if sig.size == 0:
        return sig.astype(np.float32)
    if sig.ndim > 1:
        sig = sig.mean(axis=1)

    # 1. High-pass at 100 Hz
    hp_sos = butter(2, 100.0 / (0.5 * sr), btype="highpass", output="sos")
    sig = sosfilt(hp_sos, sig)

    # 2. Presence bell at 3.2 kHz (only if Nyquist permits)
    if sr >= 16000:
        eq_sos = _peaking_eq_sos(sr, 3200.0, 1.1, 2.5)
        sig = sosfilt(eq_sos, sig)

    # 3. Smooth RMS-based soft-knee leveler
    win = max(1, int(round(0.025 * sr)))
    sq = sig * sig
    cs = np.concatenate([[0.0], np.cumsum(sq)])
    # centered moving RMS
    half = win // 2
    idx_hi = np.minimum(len(sig), np.arange(len(sig)) + half + 1)
    idx_lo = np.maximum(0, np.arange(len(sig)) - half)
    rms = np.sqrt((cs[idx_hi] - cs[idx_lo]) / np.maximum(1, idx_hi - idx_lo))
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-6))
    thresh = -18.0
    ratio = 3.0
    over = np.maximum(0.0, rms_db - thresh)
    gr_db = -over * (1.0 - 1.0 / ratio)
    sig = sig * (10.0 ** (gr_db / 20.0))

    # 4. BS.1770-4 integrated loudness normalization (clamped to sane makeup gain)
    m = measure_lufs(sig, sr)
    lufs = m["integrated_lufs"]
    if lufs > FLOOR_DB + 10.0:
        gain_db = float(np.clip(target_lufs - lufs, -24.0, 24.0))
        sig = sig * (10.0 ** (gain_db / 20.0))

    # 5. Short fade-in/out to guarantee click-free edges, then true-peak limit
    fade = min(len(sig) // 4, max(1, int(round(0.002 * sr))))
    if fade > 1:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, pi, fade))
        sig[:fade] *= ramp
        sig[-fade:] *= ramp[::-1]

    return limit_true_peak(sig, sr, ceiling_db=-1.0)


# ---------------- DC-Free Anti-Aliased Studio Click Synthesizer ----------------

def synth_click(sr: int, accent: bool, sound: str = "wood", subdiv: bool = False, pitch_st: float = 0.0) -> np.ndarray:
    """Synthesize a DC-free, band-limited studio click transient.

    Sounds:
      - "wood":  modal woodblock (two damped partials + band-passed mallet snap)
      - "beep":  cosine-ramped studio sine with subtle 2nd harmonic warmth
      - "clave": high-Q dual-mode studio clave (2.5 kHz / 3.9 kHz)
      - "rim":   acoustic sidestick / rimshot (body thump + crisp filtered snap)
    `pitch_st`: optional pitch shift in semitones (-6 to +6) so click cuts through any mix.
    """
    sound = (sound or "wood").lower()
    pf = 2.0 ** (float(np.clip(pitch_st, -6.0, 6.0)) / 12.0)
    dur = 0.042 if subdiv else 0.060
    n = max(32, int(round(sr * dur)))
    t = np.arange(n, dtype=np.float64) / float(sr)

    # Smooth cosine attack ramp (0.35 ms) eliminates aliasing edge-click while preserving punch
    atk_n = max(4, int(round(sr * 0.00035)))
    atk = np.ones(n, dtype=np.float64)
    atk[:atk_n] = 0.5 - 0.5 * np.cos(np.linspace(0.0, pi, atk_n))

    # Deterministic noise source for wood/rim transient bursts
    rng = np.random.default_rng(1770 + (1 if accent else 0) + (2 if subdiv else 0))

    if sound == "beep":
        f = (1760.0 if accent else (2200.0 if subdiv else 1320.0)) * pf
        decay = 110.0 if subdiv else 62.0
        env = atk * np.exp(-t * decay)
        x = (0.90 * np.sin(2.0 * pi * f * t) + 0.10 * np.sin(2.0 * pi * (2.0 * f) * t)) * env
        level = 0.78 if accent else (0.36 if subdiv else 0.54)
    elif sound == "clave":
        f1 = (2680.0 if accent else (3100.0 if subdiv else 2240.0)) * pf
        f2 = f1 * 1.56
        decay = 135.0 if subdiv else 95.0
        env1 = atk * np.exp(-t * decay)
        env2 = atk * np.exp(-t * (decay * 1.45))
        x = 0.72 * np.sin(2.0 * pi * f1 * t) * env1 + 0.28 * np.sin(2.0 * pi * f2 * t) * env2
        level = 0.82 if accent else (0.38 if subdiv else 0.58)
    elif sound == "rim":
        f_body = (520.0 if accent else (680.0 if subdiv else 430.0)) * pf
        f_ring = (1850.0 if accent else (2400.0 if subdiv else 1550.0)) * pf
        body = np.sin(2.0 * pi * f_body * t) * atk * np.exp(-t * 140.0)
        ring = np.sin(2.0 * pi * f_ring * t) * atk * np.exp(-t * 190.0)
        noise = rng.standard_normal(n) * atk * np.exp(-t * 420.0)
        bp = butter(2, [min(1200.0, 0.35 * sr) / (0.5 * sr), min(7500.0, 0.45 * sr) / (0.5 * sr)],
                    btype="bandpass", output="sos")
        snap = sosfilt(bp, noise)
        snap = snap / (np.max(np.abs(snap)) + 1e-9)
        x = 0.45 * body + 0.30 * ring + 0.55 * snap
        level = 0.82 if accent else (0.38 if subdiv else 0.58)
    else:  # "wood" (default)
        f1 = (1920.0 if accent else (2380.0 if subdiv else 1520.0)) * pf
        f2 = f1 * 2.756  # classic struck-bar 2nd modal ratio
        decay = 130.0 if subdiv else 92.0
        env1 = atk * np.exp(-t * decay)
        env2 = atk * np.exp(-t * (decay * 1.55))
        body = 0.72 * np.sin(2.0 * pi * f1 * t) * env1 + 0.28 * np.sin(2.0 * pi * f2 * t) * env2
        # Band-limited mallet transient (zero DC, replaces old raw DC step)
        burst = rng.standard_normal(n) * atk * np.exp(-t * 650.0)
        bp = butter(2, [min(1500.0, 0.35 * sr) / (0.5 * sr), min(6000.0, 0.45 * sr) / (0.5 * sr)],
                    btype="bandpass", output="sos")
        mallet = sosfilt(bp, burst)
        mallet = mallet / (np.max(np.abs(mallet)) + 1e-9)
        x = body + 0.24 * mallet
        level = 0.82 if accent else (0.38 if subdiv else 0.56)

    # Remove any residual DC offset & apply clean tail fade
    x = x - np.mean(x)
    tail = max(8, int(round(sr * 0.003)))
    x[-tail:] *= 0.5 + 0.5 * np.cos(np.linspace(0.0, pi, tail))
    peak = float(np.max(np.abs(x)) or 1.0)
    return (x / peak * level).astype(np.float32)


def place_click(buf: np.ndarray, pos: float, tick: np.ndarray) -> None:
    """Add `tick` into `buf` at fractional sample position `pos` via linear interpolation."""
    if pos < 0.0 or pos >= len(buf):
        return
    i0 = int(np.floor(pos))
    frac = float(pos - i0)
    n = len(tick)
    avail = min(n, len(buf) - i0)
    if avail <= 0:
        return
    if frac < 1e-6:
        buf[i0:i0 + avail] += tick[:avail]
        return
    # Fractional shift: sample k of shifted tick = (1-frac)*tick[k] + frac*tick[k-1]
    buf[i0:i0 + avail] += (1.0 - frac) * tick[:avail]
    avail2 = min(n, len(buf) - (i0 + 1))
    if avail2 > 0:
        buf[i0 + 1:i0 + 1 + avail2] += frac * tick[:avail2]
