"""
Ear demos for "hear the difference" Reels.

Builds two original 124 BPM tracks (Deck A in A minor, Deck B in E minor, with a clashing B-flat
minor version for key clashes) from scratch, then mixes them the wrong way and the right way for
each mistake the Reels teach. Every demo is a short WAV in assets/audio/demos/<name>.wav, listed in
assets/audio/demos/index.json, that reel.py plays after the narrator's line so viewers hear the
mistake and then the fix.

Run it once locally (needs numpy) and commit the output:  python demos.py
The bass parts carry harmonics up to ~1 kHz so the clashes are audible on phone speakers.
"""

import json
import pathlib
import wave

import numpy as np

ROOT = pathlib.Path(__file__).parent
OUT_DIR = ROOT / "assets" / "audio" / "demos"
SR = 44100
BPM = 124
BEAT = 60 / BPM
BAR = 4 * BEAT
LEN = 2 * BAR + 0.3          # two bars and a short tail

# name -> (wrong/right, what it sounds like). Written to index.json for reel.py and the agent.
DEMOS = {
    "bass_clash": ("wrong", "both basslines at full: the low end turns to mud"),
    "bass_swap": ("right", "bass swapped on the downbeat: one bassline at a time"),
    "drift": ("wrong", "Deck B a hair fast: the kicks start galloping"),
    "locked": ("right", "beatmatched: the kicks land as one"),
    "slam": ("wrong", "new track's fader slammed up: a jump in volume and a mess"),
    "ease_in": ("right", "fader eased up over the blend: smooth"),
    "dead_stop": ("wrong", "old track cut dead: a gap of silence before the next one"),
    "echo_out": ("right", "old track echoed out under the new one"),
    "clipping": ("wrong", "gain too hot: distorted and crunchy"),
    "clean_gain": ("right", "gain out of the red: clean and punchy"),
    "key_clash": ("wrong", "two tracks in clashing keys: sour chords"),
    "key_match": ("right", "compatible keys: the chords fit"),
    "harsh_highs": ("wrong", "both tracks' hi-hats at full: harsh and messy"),
    "highs_cut": ("right", "one deck's highs cut: crisp"),
    "run_out": ("wrong", "track runs out before the next one is ready: silence"),
    "loop_roll": ("right", "loop roll halving into the drop: buys time and sounds intentional"),
}

rng = np.random.default_rng(124)


def t_axis(n):
    return np.arange(n) / SR


def fft_filter(x, low=None, high=None, gain_above=None):
    """Filter in the frequency domain with soft (4th-order-like) edges."""
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    g = np.ones_like(f)
    if low is not None:
        g *= 1 / (1 + (low / np.maximum(f, 1)) ** 4)
    if high is not None:
        g *= 1 / (1 + (f / high) ** 4)
    if gain_above is not None:
        freq, db = gain_above
        g *= 1 + (10 ** (db / 20) - 1) / (1 + (freq / np.maximum(f, 1)) ** 4)
    return np.fft.irfft(spec * g, len(x))


# ---------------------------------------------------------------- instruments

def kick(punch=1.0):
    n = int(0.35 * SR)
    t = t_axis(n)
    freq = 48 + 120 * np.exp(-t * 30)
    phase = 2 * np.pi * np.cumsum(freq) / SR
    body = np.sin(phase) * np.exp(-t * 7.5)
    click = rng.uniform(-1, 1, n) * np.exp(-t * 400) * 0.25
    return (body + click) * 0.95 * punch


def noise_hit(length, decay, low, high=None):
    n = int(length * SR)
    x = fft_filter(rng.uniform(-1, 1, n), low=low, high=high)
    return x / (np.abs(x).max() + 1e-9) * np.exp(-t_axis(n) * decay)


HAT_OPEN = noise_hit(0.12, 30, 7000) * 0.28
HAT_CLOSED = noise_hit(0.04, 90, 8000) * 0.22
CLAP = np.concatenate([noise_hit(0.011, 150, 900, 5000) for _ in range(3)] +
                      [noise_hit(0.18, 22, 900, 5000)]) * 0.34
RIM = noise_hit(0.03, 120, 1800, 6000) * 0.22


def saw(freq, n, detune=0.0):
    t = t_axis(n)
    out = np.zeros(n)
    for d in ((-detune, 0, detune) if detune else (0,)):
        ph = (t * freq * (1 + d)) % 1.0
        out += 2 * ph - 1
    return out / (3 if detune else 1)


def bass_note(freq, length, bright=900):
    n = int(length * SR)
    t = t_axis(n)
    env = np.minimum(1, t / 0.004) * np.exp(-t * 6)
    sub = np.sin(2 * np.pi * freq * t)
    grit = fft_filter(saw(freq, n), high=bright)
    return (0.6 * sub + 0.55 * grit) * env * 0.5


def chord_stab(freqs, length=0.22):
    n = int(length * SR)
    t = t_axis(n)
    env = np.minimum(1, t / 0.003) * np.exp(-t * 11)
    x = sum(saw(f, n, detune=0.006) for f in freqs)
    return fft_filter(x, low=180, high=2600) * env * 0.16


def note(name):
    names = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9,
             "A#": 10, "B": 11}
    pitch, octave = name[:-1], int(name[-1])
    return 440.0 * 2 ** ((names[pitch] + 12 * (octave + 1) - 69) / 12)


PROGRESSIONS = {
    "Am": [("A1", ["A3", "C4", "E4", "G4"]), ("A1", ["A3", "C4", "E4", "G4"]),
           ("F1", ["F3", "A3", "C4", "E4"]), ("G1", ["G3", "B3", "D4", "F4"])],
    "Em": [("E1", ["E3", "G3", "B3", "D4"]), ("E1", ["E3", "G3", "B3", "D4"]),
           ("C2", ["C3", "E3", "G3", "B3"]), ("D2", ["D3", "F#3", "A3", "C4"])],
    "Bbm": [("A#1", ["A#3", "C#4", "F4", "G#4"]), ("A#1", ["A#3", "C#4", "F4", "G#4"]),
            ("F#1", ["F#3", "A#3", "C#4", "F4"]), ("G#1", ["G#3", "C4", "D#4", "F#4"])],
}


# ---------------------------------------------------------------- tracks

class Deck:
    """One original looping track, rendered as separate drums / bass / chords stems."""

    def __init__(self, flavor, key):
        self.flavor, self.key = flavor, key

    @staticmethod
    def _place(out, sample, at, rate=1.0):
        i = int(round(at / rate * SR))
        if i < 0:
            sample, i = sample[-i:], 0
        if i < len(out) and len(sample):
            j = min(len(out), i + len(sample))
            out[i:j] += sample[: j - i]

    def stems(self, length, start=0.0, rate=1.0):
        """Stems starting `start` seconds into the track (negative = it starts later); rate > 1 plays fast."""
        n = int(length * SR)
        drums, bass, chords = np.zeros(n), np.zeros(n), np.zeros(n)
        beats = int((length * rate + abs(start)) / BEAT) + 3
        k = kick(1.0 if self.flavor == "A" else 0.9)
        prog = PROGRESSIONS[self.key]
        for b in range(beats):
            at = b * BEAT - start          # in track time; _place divides by rate
            root, chord = prog[(b // 4) % len(prog)]
            self._place(drums, k, at, rate)
            if self.flavor == "A":
                self._place(drums, HAT_OPEN, at + BEAT / 2, rate)
                if b % 2 == 1:
                    self._place(drums, CLAP, at, rate)
                self._place(bass, bass_note(note(root), BEAT * 0.42), at + BEAT / 2, rate)
                if b % 4 in (1, 3):
                    self._place(chords, chord_stab([note(c) for c in chord]), at + BEAT * 0.75, rate)
            else:
                for s in range(4):
                    self._place(drums, HAT_CLOSED * (1.0 if s % 2 else 0.6), at + s * BEAT / 4, rate)
                if b % 4 == 3:
                    self._place(drums, RIM, at + BEAT * 0.75, rate)
                if b % 2 == 1:
                    self._place(drums, CLAP * 0.8, at, rate)
                f = note(root) * (2 if root.endswith("1") else 1)
                for s in (1, 2, 3):        # rolling 16th bass
                    self._place(bass, bass_note(f, BEAT * 0.2, 1100) * 0.85, at + s * BEAT / 4, rate)
                if b % 4 == 2:
                    self._place(chords, chord_stab([note(c) for c in chord], 0.3), at + BEAT / 2, rate)
        return {"drums": drums, "bass": bass, "chords": chords}


def mix(stems, gains=None):
    gains = gains or {}
    return sum(x * gains.get(name, 1.0) for name, x in stems.items())


def ramp(n, points):
    """Gain curve over n samples from [(seconds, gain), ...] points."""
    times = np.array([p[0] for p in points]) * SR
    return np.interp(np.arange(n), times, [p[1] for p in points])


def echo(x, delay=BEAT, feedback=0.55, taps=8):
    out = x.copy()
    d = int(delay * SR)
    for k in range(1, taps):
        if k * d >= len(x):
            break
        shifted = np.zeros_like(x)
        shifted[k * d:] = x[: len(x) - k * d] * feedback ** k
        out += fft_filter(shifted, low=300 + 120 * k, high=6000 - 400 * k)
    return out


def soft_limit(x, ceiling=0.9):
    return np.tanh(x / ceiling * 1.1) * ceiling


def finish(x):
    x = x.copy()
    fade = int(0.25 * SR)
    x[-fade:] *= np.linspace(1, 0, fade)
    start = int(0.005 * SR)
    x[:start] *= np.linspace(0, 1, start)
    return x


# ---------------------------------------------------------------- demos

def build():
    n = int(LEN * SR)
    A, B, B_clash = Deck("A", "Am"), Deck("B", "Em"), Deck("B", "Bbm")
    a, b = A.stems(LEN), B.stems(LEN)
    full_a, full_b = mix(a), mix(b)
    out = {}

    # bass: both at full vs a clean swap on the downbeat of bar 2
    out["bass_clash"] = full_a + full_b
    swap = ramp(n, [(0, 1), (BAR - 0.01, 1), (BAR, 0), (LEN, 0)])
    out["bass_swap"] = mix(a, {"bass": swap}) + mix(b, {"bass": 1 - swap, "drums": 0.85})

    # beatmatch drift vs locked (no chords, so the kicks are easy to hear)
    out["drift"] = mix(a, {"chords": 0}) + mix(B.stems(LEN, start=-0.01, rate=1.03), {"chords": 0, "bass": 0.6})
    out["locked"] = mix(a, {"chords": 0}) + mix(b, {"chords": 0, "bass": 0.6})

    # fader slammed up at bar 2 vs eased in across the blend (B's bass cut, as you would)
    slam = ramp(n, [(0, 0), (BAR - 0.01, 0), (BAR, 1.25), (LEN, 1.25)])
    out["slam"] = full_a + full_b * slam
    ease = ramp(n, [(0, 0), (LEN - 0.3, 0.85), (LEN, 0.85)])
    a_down = ramp(n, [(0, 1), (BAR, 0.9), (LEN, 0.7)])
    out["ease_in"] = full_a * a_down + mix(b, {"bass": 0}) * ease

    # old track cut dead (gap, then B comes in late) vs echoed out with B on the downbeat of bar 2
    out["dead_stop"] = full_a * ramp(n, [(0, 1), (BAR * 0.75 - 0.01, 1), (BAR * 0.75, 0), (LEN, 0)]) + \
        mix(B.stems(LEN, start=-BAR * 1.5))
    last_beat = full_a * ramp(n, [(0, 0), (BAR - BEAT - 0.01, 0), (BAR - BEAT, 1), (BAR - 0.01, 1),
                                  (BAR, 0), (LEN, 0)])
    out["echo_out"] = full_a * ramp(n, [(0, 1), (BAR - BEAT - 0.01, 1), (BAR - BEAT, 0), (LEN, 0)]) + \
        echo(last_beat) * 0.9 + mix(B.stems(LEN, start=-BAR)) * 0.9

    # clipping vs clean, matched in loudness so the distortion is the difference
    hot = fft_filter(np.clip(full_a * 4.0, -0.55, 0.55), gain_above=(3000, 3))
    out["clipping"] = hot / (np.sqrt(np.mean(hot ** 2)) + 1e-9) * np.sqrt(np.mean(full_a ** 2)) * 1.05
    out["clean_gain"] = full_a

    # key clash: A minor against B-flat minor vs A minor against E minor
    loud_keys = {"drums": 0.5, "chords": 1.6, "bass": 0.8}
    out["key_clash"] = mix(a, {"drums": 0.7}) + mix(B_clash.stems(LEN), loud_keys)
    out["key_match"] = mix(a, {"drums": 0.7}) + mix(b, loud_keys)

    # highs: both decks' hats at full and boosted vs one deck's highs cut
    b_no_bass = mix(b, {"bass": 0})
    out["harsh_highs"] = fft_filter(full_a + b_no_bass, gain_above=(6000, 9))
    out["highs_cut"] = full_a + fft_filter(b_no_bass, high=2500) * 0.9

    # track runs out vs a loop roll that halves into the drop
    out["run_out"] = full_a * ramp(n, [(0, 1), (BAR - 0.01, 1), (BAR, 0), (LEN, 0)])
    roll = np.zeros(n)
    seg = full_a[: int(BEAT * SR)]        # the first beat of the bar, looped shorter and shorter
    pos = 0
    for length, count in ((BEAT, 4), (BEAT / 2, 4), (BEAT / 4, 8), (BEAT / 8, 8)):
        piece = seg[: int(length * SR)]
        for _ in range(count):
            j = min(n, pos + len(piece))
            roll[pos:j] += piece[: j - pos]
            pos = j
    roll = fft_filter(roll * ramp(n, [(0, 0.6), (pos / SR, 1.1), (LEN, 1.1)]), low=60)
    if pos < n:
        roll[pos:] = full_b[: n - pos]
    out["loop_roll"] = roll

    missing = set(DEMOS) ^ set(out)
    assert not missing, missing
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    peaks = {}
    for name, x in out.items():
        x = soft_limit(x / max(1e-9, np.sqrt(np.mean(x ** 2))) * 0.2)      # same loudness for every demo
        loud = np.flatnonzero(np.abs(x) > 0.01)
        if len(loud):
            x = x[: min(len(x), loud[-1] + SR)]     # at most a second of silence at the end
        x = finish(x)
        peaks[name] = float(np.abs(x).max())
        with wave.open(str(OUT_DIR / f"{name}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    index = {name: {"kind": kind, "sound": sound} for name, (kind, sound) in DEMOS.items()}
    (OUT_DIR / "index.json").write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    return peaks


if __name__ == "__main__":
    for name, peak in build().items():
        print(f"{name:12s} peak {peak:.2f}")
