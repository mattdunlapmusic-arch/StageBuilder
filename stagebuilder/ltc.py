"""SMPTE linear timecode (LTC) audio: encoder and a decoder used for verification.

Supports 24, 25, 29.97 drop-frame ("29.97df") and 30 fps.
Biphase-mark coding, 80-bit frames, LSB first, sync word 0011111111111101.
"""
from __future__ import annotations

import numpy as np

SYNC = [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1]


def fps_info(fps) -> tuple[float, int, bool]:
    """-> (real frames per second, nominal frames per second, drop frame)."""
    if fps in ("29.97df", "29.97", 29.97):
        return 30000 / 1001, 30, True
    f = int(fps)
    if f not in (24, 25, 30):
        raise ValueError(f"unsupported fps {fps}")
    return float(f), f, False


def tc_to_frames(h, m, s, f, fps) -> int:
    _, nom, drop = fps_info(fps)
    total = ((h * 60 + m) * 60 + s) * nom + f
    if drop:
        mins = h * 60 + m
        total -= 2 * (mins - mins // 10)
    return total


def frames_to_tc(n: int, fps) -> tuple[int, int, int, int]:
    _, nom, drop = fps_info(fps)
    if drop:
        per10 = 17982  # frames in 10 minutes of 29.97 drop
        d, r = divmod(n, per10)
        if r > 1:
            n += 18 * d + 2 * ((r - 2) // 1798)
        else:
            n += 18 * d
    f = n % nom
    s = (n // nom) % 60
    m = (n // (nom * 60)) % 60
    h = (n // (nom * 3600)) % 24
    return h, m, s, f


def parse_tc(text: str) -> tuple[int, int, int, int]:
    parts = [int(p) for p in text.replace(";", ":").split(":")]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def fmt_tc(tc, drop=False) -> str:
    h, m, s, f = tc
    return f"{h:02d}:{m:02d}:{s:02d}{';' if drop else ':'}{f:02d}"


def frame_bits(h, m, s, f, fps, user_bits: int = 0) -> list[int]:
    _, nom, drop = fps_info(fps)
    bits = [0] * 80

    def put(start, n, val):
        for i in range(n):
            bits[start + i] = (val >> i) & 1

    put(0, 4, f % 10); put(8, 2, f // 10)
    bits[10] = 1 if drop else 0
    put(16, 4, s % 10); put(24, 3, s // 10)
    put(32, 4, m % 10); put(40, 3, m // 10)
    put(48, 4, h % 10); put(56, 2, h // 10)
    for i, start in enumerate((4, 12, 20, 28, 36, 44, 52, 60)):
        put(start, 4, (user_bits >> (4 * i)) & 0xF)
    bits[64:80] = SYNC
    # polarity correction bit: 27 for 24/30 fps, 59 for 25 fps
    pol = 59 if nom == 25 else 27
    bits[pol] = 0
    zeros = bits.count(0)
    if zeros % 2:  # make the number of zeros even so every frame starts on the same polarity
        bits[pol] = 1
    return bits


def encode(start_tc, seconds: float, fps=30, sr: int = 48000, level_db: float = -8.0) -> np.ndarray:
    """Return mono float32 LTC audio starting at `start_tc` for `seconds`."""
    real_fps, _, _ = fps_info(fps)
    start = tc_to_frames(*start_tc, fps)
    n_frames = int(np.ceil(seconds * real_fps)) + 1
    total = int(round(seconds * sr))
    samples_per_bit = sr / real_fps / 80.0
    # build a list of half-bit levels
    out = np.empty(int(np.ceil(n_frames * 80 * samples_per_bit)) + 4, dtype=np.float32)
    level = 1.0
    pos = 0.0
    idx = 0
    for k in range(n_frames):
        for b in frame_bits(*frames_to_tc(start + k, fps), fps):
            # transition at bit start
            level = -level
            half1_end = pos + samples_per_bit / 2
            end = pos + samples_per_bit
            a, bnd, c = int(round(pos)), int(round(half1_end)), int(round(end))
            out[a:bnd] = level
            if b:
                level = -level
            out[bnd:c] = level
            pos = end

    out = out[:total]
    # SMPTE 12M rise-time shaping (~25 us 10-90%) via smooth raised-cosine (Hann) kernel
    # calibrated across 44.1 / 48 / 96 kHz without boxcar sinc-ringing
    k = max(3, int(round(25e-6 * sr * 2.0)) | 1)
    win = np.hanning(k + 2)[1:-1]
    win = (win / win.sum()).astype(np.float32)
    out = np.convolve(out, win, mode="same").astype(np.float32)
    return out * (10 ** (level_db / 20))


def decode(sig: np.ndarray, sr: int, fps=30) -> list[tuple[int, tuple]]:
    """Decode LTC audio. Returns [(sample_index, (h, m, s, f)), ...]."""
    real_fps, _, _ = fps_info(fps)
    spb = sr / real_fps / 80.0
    sgn = np.sign(sig)
    sgn[sgn == 0] = 1
    edges = np.nonzero(np.diff(sgn))[0] + 1
    if len(edges) < 2:
        return []
    bits, bit_pos = [], []
    i = 0
    iv = np.diff(edges)
    while i < len(iv):
        if iv[i] > 0.75 * spb:          # long interval: a 0
            bits.append(0); bit_pos.append(edges[i]); i += 1
        elif i + 1 < len(iv) and iv[i] < 0.75 * spb and iv[i + 1] < 0.75 * spb:  # two shorts: a 1
            bits.append(1); bit_pos.append(edges[i]); i += 2
        else:
            i += 1
    out = []
    j = 0
    while j + 80 <= len(bits):
        if bits[j + 64:j + 80] == SYNC:
            fb = bits[j:j + 80]

            def get(start, n):
                return sum(fb[start + q] << q for q in range(n))
            f = get(0, 4) + 10 * get(8, 2)
            s = get(16, 4) + 10 * get(24, 3)
            m = get(32, 4) + 10 * get(40, 3)
            h = get(48, 4) + 10 * get(56, 2)
            out.append((int(bit_pos[j]), (h, m, s, f)))
            j += 80
        else:
            j += 1
    return out
