"""
Cue Point reel renderer.

Makes a 1080x1920 Reel from a list of scenes:
  - background: pre-rendered Blender clips of the Cue Point controller (assets/clips/<action>.mp4),
    one per scene, chosen by the scene's "action"
  - animated overlay drawn here with Pillow: pop-in headline, control label, captions,
    progress bar, swipe transitions, and 2D diagrams for ideas a controller shot can't show
  - audio: Piper voiceover per scene + an original 124 BPM house loop that ducks under the voice,
    and "hear the difference" ear demos (assets/audio/demos, made by demos.py) that play after a
    scene's line with the loop cut, so viewers hear the mistake and the fix

Only needs Pillow and ffmpeg, so it runs on the free GitHub runner in a minute or two.
"""

import array
import json
import math
import os
import pathlib
import random
import shutil
import subprocess
import wave

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = pathlib.Path(__file__).parent
CLIP_DIR = ROOT / "assets" / "clips"
BED_PATH = ROOT / "assets" / "audio" / "bed_124.wav"
DEMO_DIR = ROOT / "assets" / "audio" / "demos"
W, H, FPS = 1080, 1920, 30
BPM = 124
SR = 44100
GAP = 0.35          # silence after each scene's voice
END_HOLD = 0.8      # extra time on the last scene
M = 90              # side margin

CLIP_ACTIONS = {
    "overview": "the whole controller, jogs spinning (hooks, recaps, general advice)",
    "eq_low": "both low EQ knobs swapping: one cuts as the other comes back (bass swap, muddy bass)",
    "eq_high": "high EQ knobs trading (hi-hats, harsh blends)",
    "eq_mid": "mid EQ knob cutting (vocal clashes)",
    "trim": "trim/gain knob turning up into the red, then back down (gain staging, volume jumps)",
    "filter": "filter knob sweeping (filter fades, smooth exits)",
    "channel_fader": "channel faders: one up, one down (blending, fading in and out)",
    "crossfader": "crossfader sliding across (cuts, quick swaps)",
    "hot_cue": "hot cue pads pressed one by one (hot cues, jumping to a drop)",
    "loop": "loop pad pressed, pads counting 1-2-3-4 (loops, panic loop, buying time)",
    "jog": "jog wheel nudged forward and back (beatmatching by ear, fixing drift)",
    "tempo": "tempo slider moving (pitch, BPM changes, tempo range)",
    "fx_echo": "echo FX pressed, ripples spreading as the track fades (echo out, rescues)",
    "play_cue": "cue then play buttons on a deck (cueing, starting a track on the one)",
    "headphone_cue": "headphone cue button lighting up (pre-listening in headphones)",
}
DIAGRAM_ACTIONS = {
    "phrase": "animated 8-bar / 32-beat phrase counter (phrasing, when to start the next track)",
    "beatgrid": "two decks' kick drums drifting, then locking together (beatmatching, drift)",
    "camelot": "Camelot key wheel lighting up compatible keys (harmonic mixing, key clashes)",
    "meter": "big level meter hitting the red, then settling (gain staging, master levels)",
    "quiz": "A/B/C answer cards for a what-would-you-do quiz (needs \"options\"); a quiz scene after the first "
            "runs a 3-2-1 countdown, and one with \"answer\" set lights up the right card (quiz reels only)",
}
ACTIONS = {**CLIP_ACTIONS, **DIAGRAM_ACTIONS}


def _load_demos():
    try:
        return json.loads((DEMO_DIR / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


DEMOS = _load_demos()     # name -> {"kind": "wrong" | "right", "sound": what you hear}
DEMO_LEAD = 0.15          # pause between the end of the line and the demo
DEMO_TAIL = 0.25          # pause after the demo before the next scene
RED = (255, 72, 60, 255)

YELLOW = (245, 197, 24, 255)
WHITE = (255, 255, 255, 255)
BLACK = (0, 0, 0, 255)

# ---------------------------------------------------------------- small helpers


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def ease_out_cubic(p):
    p = clamp(p)
    return 1 - (1 - p) ** 3


def ease_out_back(p, s=1.7):
    p = clamp(p) - 1
    return 1 + p * p * ((s + 1) * p + s)


def beat_env(t, decay=0.22):
    beat = 60 / BPM
    return math.exp(-((t % beat) / beat) / decay)


_FONT_CACHE = {}


def font(size, bold=True):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    names = (["DejaVuSans-Bold.ttf", "VeraBd.ttf", "Arial Bold.ttf", "arialbd.ttf"] if bold
             else ["DejaVuSans.ttf", "Vera.ttf", "Arial.ttf", "arial.ttf"])
    folders = [os.environ.get("CUEPOINT_FONT_DIR", ""), "/usr/share/fonts/truetype/dejavu", "/Library/Fonts",
               "/System/Library/Fonts/Supplemental", "C:/Windows/Fonts"]
    for folder in folders:
        for name in names:
            path = os.path.join(folder, name)
            if folder and os.path.exists(path):
                _FONT_CACHE[key] = ImageFont.truetype(path, size)
                return _FONT_CACHE[key]
    _FONT_CACHE[key] = ImageFont.load_default(size=size)
    return _FONT_CACHE[key]


def text_sprite(text, fnt, fill, stroke=0, shadow=True):
    """Render text to a transparent sprite. Returns (image, (ox, oy)) where (ox, oy) is the text origin inside it."""
    l, t, r, b = fnt.getbbox(text, stroke_width=stroke)
    pad = 26
    img = Image.new("RGBA", (r - l + 2 * pad, b - t + 2 * pad), (0, 0, 0, 0))
    origin = (pad - l, pad - t)
    if shadow:
        sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((origin[0], origin[1] + 7), text, font=fnt, fill=(0, 0, 0, 210),
                                stroke_width=stroke, stroke_fill=(0, 0, 0, 210))
        img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(10)))
    ImageDraw.Draw(img).text(origin, text, font=fnt, fill=fill, stroke_width=stroke, stroke_fill=BLACK)
    return img, origin


def paste(base, img, x, y, alpha=1.0):
    """Alpha-composite img onto base at (x, y), clipping at the edges, with optional extra transparency."""
    x, y = int(round(x)), int(round(y))
    if alpha <= 0:
        return
    if alpha < 1:
        img = img.copy()
        img.putalpha(img.getchannel("A").point(lambda a: int(a * alpha)))
    sx, sy = max(0, -x), max(0, -y)
    dx, dy = max(0, x), max(0, y)
    w = min(img.width - sx, base.width - dx)
    h = min(img.height - sy, base.height - dy)
    if w <= 0 or h <= 0:
        return
    base.alpha_composite(img, dest=(dx, dy), source=(sx, sy, sx + w, sy + h))


def scaled(img, s):
    if abs(s - 1) < 0.01:
        return img
    return img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.BICUBIC)


def rounded(size, radius, fill):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius, fill=fill)
    return img


# ---------------------------------------------------------------- audio

def tts(text, out_wav, reels_cfg):
    """Voice one scene into a WAV. Piper on GitHub; macOS `say` as a stand-in for local previews."""
    piper = ROOT / reels_cfg.get("piper_bin", "piper/piper")
    if piper.exists():
        base = [str(piper), "--model", str(ROOT / reels_cfg["voice_model"]), "--output_file", str(out_wav)]
        try:
            subprocess.run(base + ["--length_scale", str(reels_cfg.get("length_scale", 0.92))],
                           input=text.encode("utf-8"), check=True, capture_output=True)
        except subprocess.CalledProcessError:
            subprocess.run(base, input=text.encode("utf-8"), check=True, capture_output=True)
        return
    if shutil.which("say"):
        aiff = out_wav.with_suffix(".aiff")
        subprocess.run(["say", "-r", "200", "-o", str(aiff), text], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", "22050", "-ac", "1",
                        "-sample_fmt", "s16", str(out_wav)], check=True)
        return
    raise RuntimeError("No voice engine: Piper isn't installed")


def wav_seconds(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def build_voice_track(wavs, durations, out_path):
    params, audio = None, b""
    for path, dur in zip(wavs, durations):
        with wave.open(str(path)) as w:
            params = params or w.getparams()
            frames = w.readframes(w.getnframes())
            rate, width, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
        need = int(round(dur * rate)) * width * ch
        audio += frames[:need] + b"\x00" * max(0, need - len(frames))
    with wave.open(str(out_path), "wb") as w:
        w.setparams(params)
        w.writeframes(audio)


def _write_wav(path, samples, rate=SR):
    data = array.array("h", (int(max(-1.0, min(1.0, s)) * 32767) for s in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())


def make_bed(path=BED_PATH, bars=4):
    """An original 4-bar 124 BPM house loop (kick, offbeat hats, clap, sub bass), written as a WAV."""
    rng = random.Random(124)
    beat = 60 / BPM
    n = int(SR * beat * 4 * bars)
    out = [0.0] * n

    def add(start, samples):
        for i, v in enumerate(samples):
            j = start + i
            if j < n:
                out[j] += v

    kick, ph = [], 0.0
    for i in range(int(0.32 * SR)):
        t = i / SR
        ph += 2 * math.pi * (46 + 110 * math.exp(-t * 32)) / SR
        kick.append(0.95 * math.exp(-t * 8) * math.sin(ph))

    def noise_burst(length, decay, hp=0.0):
        s, prev_in, prev_out = [], 0.0, 0.0
        for i in range(int(length * SR)):
            x = rng.uniform(-1, 1)
            y = x - prev_in + hp * prev_out    # one-pole high-pass
            prev_in, prev_out = x, y
            s.append(y * math.exp(-i / SR * decay))
        return s

    hat = [v * 0.22 for v in noise_burst(0.09, 45, hp=0.6)]
    clap = []
    for _ in range(3):  # three quick hits, like a real clap
        clap += [v * 0.32 for v in noise_burst(0.012, 120, hp=0.2)]
    clap += [v * 0.3 for v in noise_burst(0.16, 24, hp=0.2)]

    roots = [55.0, 55.0, 65.41, 49.0]          # A1, A1, C2, G1: one root per bar, an original simple sub line
    for b in range(bars * 4):
        start = int(b * beat * SR)
        add(start, kick)
        add(int((b + 0.5) * beat * SR), hat)
        if b % 2 == 1:
            add(start, clap)
        f = roots[(b // 4) % 4]
        bass = [0.32 * math.sin(2 * math.pi * f * i / SR) * min(1, i / 300) * math.exp(-i / SR * 5)
                for i in range(int(0.22 * SR))]
        add(int((b + 0.5) * beat * SR), bass)
    peak = max(abs(v) for v in out)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_wav(path, [v / peak * 0.9 for v in out])
    return path


def build_music_track(total, boundaries, out_path, quiet=()):
    """Loop the bed to the reel's length, add a whoosh into each scene change, fade the end.
    `quiet` is a list of (start, end) seconds where the loop drops out so an ear demo plays alone."""
    if not BED_PATH.exists():
        make_bed()
    with wave.open(str(BED_PATH)) as w:
        bed = array.array("h", w.readframes(w.getnframes()))
    n = int(total * SR)
    out = [bed[i % len(bed)] / 32767 * 0.5 for i in range(n)]
    rng = random.Random(7)
    wl = int(0.45 * SR)
    for b in boundaries:
        start = int((b - 0.32) * SR)
        lp = 0.0
        for i in range(wl):
            j = start + i
            if 0 <= j < n:
                p = i / wl
                cutoff = 0.02 + 0.5 * p                     # brighter as it rises into the cut
                lp += cutoff * (rng.uniform(-1, 1) - lp)
                env = (p / 0.7) ** 2 if p < 0.7 else (1 - p) / 0.3
                out[j] += lp * 0.55 * env
    edge = int(0.06 * SR)
    for a, b in quiet:
        i0, i1 = max(0, int(a * SR) - edge), min(n, int(b * SR) + edge)
        for i in range(i0, i1):
            g = min(1.0, max(0.0, (int(a * SR) - i) / edge, (i - int(b * SR)) / edge))
            out[i] *= g
    fade = min(n, int(0.6 * SR))
    for i in range(fade):
        out[n - fade + i] *= 1 - i / fade
    _write_wav(out_path, out)


def read_demo(name):
    """A demo's samples (floats) at 44.1 kHz."""
    with wave.open(str(DEMO_DIR / f"{name}.wav")) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1
        data = array.array("h", w.readframes(w.getnframes()))
    return [v / 32767 for v in data]


def demo_envelope(samples):
    """Loudness per video frame (0..1) for the level meter."""
    step = SR // FPS
    env = []
    for f in range(0, len(samples), step):
        chunk = samples[f:f + step]
        env.append(math.sqrt(sum(v * v for v in chunk) / max(1, len(chunk))))
    peak = max(env) if env else 1
    smooth, held = [], 0.0
    for e in env:               # fast attack, slow release, like a real meter
        held = max(e / (peak or 1), held * 0.8)
        smooth.append(min(1.0, math.sqrt(held)))
    return smooth


def build_demo_track(total, placed, out_path):
    """Put each demo at its start time on an otherwise silent track. placed = [(start_seconds, samples)]."""
    n = int(total * SR)
    out = [0.0] * n
    for start, samples in placed:
        i0 = int(start * SR)
        for i, v in enumerate(samples):
            if i0 + i < n:
                out[i0 + i] += v
    _write_wav(out_path, out)


# ---------------------------------------------------------------- overlay


class SceneArt:
    """Pre-rendered pieces for one scene's overlay."""

    def __init__(self, scene, index, total, start, dur, voice_dur, demo_env=None):
        self.i, self.total, self.start, self.dur, self.voice_dur = index, total, start, dur, voice_dur
        self.is_rule = index == total - 1 and total > 1
        self.action = scene.get("action", "overview")
        text = scene.get("text", "").strip()
        self.words = self._layout_headline(text)
        self.label = self._label(scene.get("label", ""))
        self.captions = self._captions(scene.get("voice", ""))
        self.options = [str(o).strip() for o in (scene.get("options") or []) if str(o).strip()][:3]
        ans = scene.get("answer", -1)
        self.answer = ans if isinstance(ans, int) and 0 <= ans < len(self.options) else -1
        self.quiz_rows = self._quiz_rows() if self.options else []
        self.demo = scene.get("demo") if scene.get("demo") in DEMOS and not self.is_rule else ""
        self.demo_env = demo_env or []
        self.demo_at = voice_dur + DEMO_LEAD          # when the demo starts, in scene time
        self.verdict = self._verdict(DEMOS[self.demo]["kind"]) if self.demo else None
        if self.is_rule:
            self.card = self._rule_card(text)

    QUIZ_ROW_H, QUIZ_GAP = 104, 18

    def _quiz_rows(self):
        """Each answer card in three looks: asking, the right answer (yellow) and a wrong one (dimmed, red X)."""
        rows, w, h = [], W - 2 * M, self.QUIZ_ROW_H
        for k, opt in enumerate(self.options):
            size = 46
            while size > 32 and font(size).getlength(opt) > w - 150:
                size -= 2
            f, letter = font(size), "ABC"[k]
            looks = {}
            for look in ("ask", "right", "wrong"):
                card = rounded((w, h), 26, YELLOW if look == "right" else (16, 16, 20, 235))
                d = ImageDraw.Draw(card)
                if look != "right":
                    d.rounded_rectangle([0, 0, w - 1, h - 1], 26, outline=(255, 255, 255, 70), width=2)
                cx, cy, r = 64, h // 2, 34
                badge = {"ask": YELLOW, "right": BLACK, "wrong": (230, 70, 60, 255)}[look]
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=badge)
                if look == "ask":
                    d.text((cx, cy), letter, font=font(40), fill=BLACK, anchor="mm")
                elif look == "right":       # a check mark
                    d.line([(cx - 15, cy + 1), (cx - 4, cy + 13), (cx + 17, cy - 12)], fill=YELLOW, width=8,
                           joint="curve")
                else:                       # an X
                    for a, b in (((-12, -12), (12, 12)), ((-12, 12), (12, -12))):
                        d.line([(cx + a[0], cy + a[1]), (cx + b[0], cy + b[1])], fill=WHITE, width=7)
                fill = BLACK if look == "right" else (WHITE if look == "ask" else (255, 255, 255, 150))
                d.text((126, cy), opt, font=f, fill=fill, anchor="lm")
                looks[look] = card
            rows.append(looks)
        return rows

    def _verdict(self, kind):
        """Big badge shown while a demo plays: a red X 'WRONG' or a yellow check 'RIGHT'."""
        right = kind == "right"
        word = "RIGHT" if right else "WRONG"
        f = font(72)
        card = rounded((int(f.getlength(word)) + 190, 128), 64, YELLOW if right else RED)
        d = ImageDraw.Draw(card)
        cx, cy, r = 70, 64, 40
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BLACK if right else WHITE)
        if right:
            d.line([(cx - 18, cy + 1), (cx - 5, cy + 15), (cx + 20, cy - 14)], fill=YELLOW, width=9, joint="curve")
        else:
            for a, b in (((-14, -14), (14, 14)), ((-14, 14), (14, -14))):
                d.line([(cx + a[0], cy + a[1]), (cx + b[0], cy + b[1])], fill=RED, width=9)
        d.text((134, cy), word, font=f, fill=BLACK if right else WHITE, anchor="lm")
        return card

    def _layout_headline(self, text):
        tokens, emph = [], False
        for raw in text.split():          # *word* (or *two words*) is highlighted in yellow
            if raw.startswith("*"):
                emph = True
            word = raw.replace("*", "")
            if word:
                tokens.append((word, emph))
            if "*" in raw[1:]:
                emph = False
        size, f, space, lines = 104, font(104), 0, []
        for size in (104, 94, 84, 76):
            f = font(size)
            space = f.getlength(" ")
            lines, line, width = [], [], 0
            for word, e in tokens:
                wlen = f.getlength(word)
                if line and width + space + wlen > W - 2 * M:
                    lines.append(line)
                    line, width = [], 0
                line.append((word, e, wlen))
                width += (space if len(line) > 1 else 0) + wlen
            if line:
                lines.append(line)
            if len(lines) <= 4:
                break
        words, y, lh = [], 330, int(size * 1.14)
        for line in lines:
            x = M
            for word, e, wlen in line:
                img, origin = text_sprite(word, f, YELLOW if e else WHITE)
                words.append({"img": img, "x": x - origin[0], "y": y - origin[1], "n": len(words)})
                x += wlen + space
            y += lh
        self.headline_bottom = 330 + lh * max(0, len(lines) - 1) + size + 10
        return words

    def _label(self, text):
        text = (text or "").strip().upper()[:28]
        if not text:
            return None
        f = font(40)
        tw = int(f.getlength(text))
        chip = rounded((tw + 64, 74), 37, YELLOW)
        ImageDraw.Draw(chip).text((32, 37), text, font=f, fill=BLACK, anchor="lm")
        out = Image.new("RGBA", (chip.width, chip.height + 26), (0, 0, 0, 0))
        out.alpha_composite(chip)
        cx = 60
        ImageDraw.Draw(out).polygon([(cx - 16, 72), (cx + 16, 72), (cx, 96)], fill=YELLOW)
        return out

    def _captions(self, voice):
        chunks, cur = [], []
        for w in voice.split():
            cur.append(w)
            if len(cur) >= 4 or w[-1:] in ".,!?;:":
                chunks.append(" ".join(cur))
                cur = []
        if cur:
            chunks.append(" ".join(cur))
        total_chars = sum(len(c) + 3 for c in chunks) or 1
        t, out = 0.0, []
        f = font(54)
        for c in chunks:
            img, _ = text_sprite(c, f, WHITE, stroke=6, shadow=False)
            if img.width > W - 2 * M:
                img = scaled(img, (W - 2 * M) / img.width)
            out.append({"img": img, "t": t})
            t += self.voice_dur * (len(c) + 3) / total_chars
        return out

    def _rule_card(self, text):
        clean = text.replace("*", "")
        f = font(88)
        lines, line = [], ""
        for word in clean.split():
            test = f"{line} {word}".strip()
            if f.getlength(test) <= W - 2 * M - 80 or not line:
                line = test
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
        lh = 104
        card = rounded((W - 2 * M, 80 + lh * len(lines)), 28, YELLOW)
        d = ImageDraw.Draw(card)
        for k, ln in enumerate(lines):
            d.text((40, 40 + k * lh), ln, font=f, fill=BLACK)
        tag, _ = text_sprite("THE RULE", font(36), WHITE)
        return {"card": card, "tag": tag}


def _top_gradient():
    g = Image.new("L", (1, 980))
    for y in range(980):
        g.putpixel((0, y), int(185 * (1 - y / 980) ** 1.6))
    grad = Image.new("RGBA", (W, 980), (0, 0, 0, 255))
    grad.putalpha(g.resize((W, 980)))
    return grad


def follow_card(line):
    """End card under the rule: 'FOLLOW @cuepoint.daily' and a one-line reason to follow."""
    big, small = font(50), font(36, bold=False)
    head = [("FOLLOW ", WHITE), ("@cuepoint.daily", YELLOW)]
    head_w = sum(big.getlength(s) for s, _ in head)
    sub = (line or "").strip()
    while sub and small.getlength(sub) > W - 2 * M - 120:
        sub = sub.rsplit(" ", 1)[0] if " " in sub else sub[:-1]
    h = 104 + (56 if sub else 0)
    card = rounded((int(max(head_w, small.getlength(sub)) + 96), h), 30, (10, 10, 12, 225))
    d = ImageDraw.Draw(card)
    d.rounded_rectangle([0, 0, card.width - 1, card.height - 1], 30, outline=YELLOW, width=4)
    x = (card.width - head_w) / 2
    for s, fill in head:
        d.text((x, 30), s, font=big, fill=fill)
        x += big.getlength(s)
    if sub:
        d.text(((card.width - small.getlength(sub)) / 2, 98), sub, font=small, fill=(235, 235, 235, 255))
    return card


def sound_on_tag():
    """'SOUND ON' pill with a speaker icon, shown on the hook of Reels that have ear demos."""
    f = font(34)
    text = "SOUND ON"
    tag = rounded((int(f.getlength(text)) + 118, 66), 33, (10, 10, 12, 225))
    d = ImageDraw.Draw(tag)
    d.rounded_rectangle([0, 0, tag.width - 1, tag.height - 1], 33, outline=YELLOW, width=3)
    x, cy = 28, 33
    d.rectangle([x, cy - 8, x + 10, cy + 8], fill=YELLOW)
    d.polygon([(x + 10, cy - 8), (x + 24, cy - 18), (x + 24, cy + 18), (x + 10, cy + 8)], fill=YELLOW)
    for r in (10, 18):
        d.arc([x + 22 - r, cy - r, x + 22 + r, cy + r], -50, 50, fill=YELLOW, width=4)
    d.text((x + 56, cy), text, font=f, fill=WHITE, anchor="lm")
    return tag


def share_chip(line):
    """'Send this to the DJ who...' chip with a paper-plane icon, under the follow card."""
    line = (line or "").strip()
    if not line:
        return None
    size = 36
    while size > 26 and font(size).getlength(line) > W - 2 * M - 100:      # shrink before cutting words
        size -= 2
    f = font(size)
    while f.getlength(line) > W - 2 * M - 100 and " " in line:
        line = line.rsplit(" ", 1)[0]
    chip = rounded((int(f.getlength(line)) + 112, 76), 38, YELLOW)
    d = ImageDraw.Draw(chip)
    x, cy = 30, 38
    d.polygon([(x, cy - 2), (x + 38, cy - 16), (x + 26, cy + 16)], fill=BLACK)      # paper plane
    d.polygon([(x + 12, cy + 2), (x + 38, cy - 16), (x + 18, cy + 14)], fill=(60, 50, 10, 255))
    d.text((x + 56, cy), line, font=f, fill=BLACK, anchor="lm")
    return chip


class Overlay:
    def __init__(self, arts, follow_line="", share_line=""):
        self.arts = arts
        self.follow = follow_card(follow_line)
        self.share = share_chip(share_line)
        self.sound_on = sound_on_tag() if any(a.demo for a in arts) else None
        self.listen, _ = text_sprite("LISTEN", font(40), (255, 255, 255, 230))
        self.grad = _top_gradient()
        self.brand, _ = text_sprite("CUE POINT", font(34), YELLOW, shadow=False)
        self.counters = [text_sprite(f"{a.i + 1}/{a.total}", font(32), (255, 255, 255, 170), shadow=False)[0]
                         for a in arts]
        self.digits = {n: text_sprite(str(n), font(104), WHITE)[0] for n in (1, 2, 3)}

    def frame(self, t):
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        art = next((a for a in self.arts if a.start <= t < a.start + a.dur), self.arts[-1])
        lt = t - art.start
        img.alpha_composite(self.grad)
        self._progress(img, art, lt)
        if art.action in DIAGRAM_ACTIONS:
            getattr(self, f"_dia_{art.action}")(img, art, lt)
        if art.is_rule:
            self._rule(img, art, lt)
            self._follow(img, art, lt)
        else:
            self._headline(img, art, lt)
        self._label(img, art, lt)
        self._caption(img, art, lt)
        self._demo(img, art, lt)
        if self.sound_on is not None and art.i == 0:
            paste(img, self.sound_on, W - M - self.sound_on.width, 246)
        self._swipe(img, t)
        return img

    # --- pieces

    def _progress(self, img, art, lt):
        d = ImageDraw.Draw(img)
        n, gap, y = art.total, 10, 176
        seg = (W - 2 * M - (n - 1) * gap) / n
        for k in range(n):
            x0 = M + k * (seg + gap)
            d.rounded_rectangle([x0, y, x0 + seg, y + 8], 4, fill=(255, 255, 255, 70))
            fill = 1.0 if k < art.i else (clamp(lt / art.dur) if k == art.i else 0)
            if fill > 0:
                d.rounded_rectangle([x0, y, x0 + max(8, seg * fill), y + 8], 4, fill=YELLOW)
        paste(img, self.brand, M - 26, 200 - 26)
        c = self.counters[art.i]
        paste(img, c, W - M - c.width + 26, 202 - 26)

    def _headline(self, img, art, lt):
        for w in art.words:
            if art.i == 0:      # frame 0 is the thumbnail: the hook is already on screen, full size
                s, alpha = 1.0, 1.0
            else:
                p = clamp((lt - 0.1 - w["n"] * 0.07) / 0.3)
                alpha = clamp(p * 3)
                s = 0.55 + 0.45 * ease_out_back(p)
            if alpha <= 0:
                continue
            spr = scaled(w["img"], s)
            cx, cy = w["x"] + w["img"].width / 2, w["y"] + w["img"].height / 2
            paste(img, spr, cx - spr.width / 2, cy - spr.height / 2, alpha)
        if art.words:   # beat bar under the headline: grows on every kick
            d = ImageDraw.Draw(img)
            grow = ease_out_cubic(clamp((lt - 0.2) / 0.4)) if art.i else 1
            width = (120 + 70 * beat_env(art.start + lt)) * grow
            y = art.headline_bottom + 18
            if width > 4:
                d.rounded_rectangle([M, y, M + width, y + 10], 5, fill=YELLOW)

    def _rule(self, img, art, lt):
        p = ease_out_back(clamp(lt / 0.35))
        card = scaled(art.card["card"], 0.88 + 0.12 * p)
        paste(img, art.card["tag"], M - 26, 300 - 26, clamp(lt / 0.3))
        paste(img, card, W / 2 - card.width / 2, 370 + (art.card["card"].height - card.height) / 2,
              clamp(lt / 0.15))

    def _follow(self, img, art, lt):
        p = ease_out_cubic(clamp((lt - 0.45) / 0.35))
        if p <= 0:
            return
        top = 370 + art.card["card"].height + 60
        if art.label is not None and art.action not in DIAGRAM_ACTIONS:
            top += art.label.height + 10
        share_h = self.share.height + 24 if self.share is not None else 0
        top = min(top, 1150 - self.follow.height - share_h)       # stay clear of the captions
        paste(img, self.follow, W / 2 - self.follow.width / 2, top + 40 * (1 - p), p)
        if self.share is not None:
            q = ease_out_back(clamp((lt - 0.8) / 0.35))
            if q > 0:
                chip = scaled(self.share, 0.85 + 0.15 * q)
                y = top + self.follow.height + 24 + (self.share.height - chip.height) / 2
                paste(img, chip, W / 2 - chip.width / 2, y, clamp(q * 2))

    def _label(self, img, art, lt):
        if art.label is None or art.action in DIAGRAM_ACTIONS:
            return
        p = ease_out_cubic(clamp((lt - 0.3) / 0.35))
        x = -art.label.width + (M + art.label.width) * p
        top = max(art.headline_bottom + 70, 760) if not art.is_rule else 370 + art.card["card"].height + 50
        paste(img, art.label, x, top, clamp(p * 2))

    def _demo(self, img, art, lt):
        """While an ear demo plays: the WRONG/RIGHT badge and a level meter that moves with the sound."""
        if not art.demo:
            return
        u = lt - art.demo_at
        if u < -0.05 or u > len(art.demo_env) / FPS + 0.1:
            return
        p = ease_out_back(clamp((u + 0.05) / 0.3))
        badge = scaled(art.verdict, 0.7 + 0.3 * p)
        top = 1140
        paste(img, badge, W / 2 - badge.width / 2, top + (art.verdict.height - badge.height) / 2, clamp(p * 2))
        d = ImageDraw.Draw(img)
        f = int(clamp(u, 0, 99) * FPS)
        level = art.demo_env[min(f, len(art.demo_env) - 1)] if art.demo_env and u >= 0 else 0
        bars, gap, x0, base, tall = 21, 12, M + 40, 1400, 170
        bw = (W - 2 * x0 - (bars - 1) * gap) / bars
        col = YELLOW if DEMOS[art.demo]["kind"] == "right" else RED
        for k in range(bars):
            shape = 0.35 + 0.65 * math.sin(math.pi * (k + 0.5) / bars)          # taller in the middle
            wob = 0.75 + 0.25 * math.sin(k * 2.3 + f * 0.9)
            h = max(14, tall * (0.12 + 0.88 * level) * shape * wob)
            x = x0 + k * (bw + gap)
            d.rounded_rectangle([x, base - h / 2, x + bw, base + h / 2], int(bw / 2), fill=col)
        paste(img, self.listen, W / 2 - self.listen.width / 2, base + tall / 2 + 10, clamp(p * 2))

    def _caption(self, img, art, lt):
        cur = None
        for c in art.captions:
            if c["t"] <= lt:
                cur = c
        if cur is None or lt > art.voice_dur + 0.15:
            return
        s = 0.86 + 0.14 * ease_out_back(clamp((lt - cur["t"]) / 0.14))
        spr = scaled(cur["img"], s)
        paste(img, spr, W / 2 - spr.width / 2, 1290 - spr.height / 2)

    def _swipe(self, img, t):
        for a in self.arts[1:]:
            u = (t - a.start + 0.13) / 0.26        # 0..1 across the cut
            if 0 <= u <= 1:
                d = ImageDraw.Draw(img)
                slant = 700
                lead = -slant + (W + 2 * slant) * u * 1.6
                tail = lead - (W + slant) * 1.25
                d.polygon([(tail, 0), (lead, 0), (lead - slant, H), (tail - slant, H)], fill=(245, 197, 24, 235))

    # --- diagrams (2D animations for ideas a controller shot can't show)

    def _panel(self, img, top=740, height=475):
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([M - 20, top, W - M + 20, top + height], 34, fill=(8, 8, 10, 205),
                            outline=(255, 255, 255, 40), width=2)
        return d

    @staticmethod
    def _center_text(d, text, y, fill=WHITE, size=38):
        d.text((W / 2, y), text, font=font(size), fill=fill, anchor="mm")

    def _dia_phrase(self, img, art, lt):
        d = self._panel(img)
        self._center_text(d, "1 PHRASE = 8 BARS = 32 BEATS", 786, (255, 255, 255, 200), 34)
        beats = lt * 32 / max(1.0, 0.75 * art.dur)
        bw, bh, gx = 196, 110, 18
        for bar in range(8):
            row, col = divmod(bar, 4)
            x0 = M + 10 + col * (bw + gx)
            y0 = 826 + row * (bh + 22)
            d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], 18, fill=(255, 255, 255, 25))
            d.text((x0 + 16, y0 + 12), f"BAR {bar + 1}", font=font(24), fill=(255, 255, 255, 150))
            for k in range(4):
                bx = x0 + 18 + k * 42
                col_ = YELLOW if beats > bar * 4 + k else (255, 255, 255, 50)
                d.rounded_rectangle([bx, y0 + 56, bx + 30, y0 + 92], 7, fill=col_)
        if beats > 32:
            pulse = beat_env(art.start + lt, 0.4)
            y = 1100
            d.rounded_rectangle([M + 60, y, W - M - 60, y + 74], 37, fill=(245, 197, 24, int(150 + 105 * pulse)))
            d.text((W / 2, y + 37), "NEW PHRASE: MIX IN HERE", font=font(38), fill=BLACK, anchor="mm")

    def _dia_beatgrid(self, img, art, lt):
        d = self._panel(img)
        lock = ease_out_cubic(clamp(lt / max(0.8, 0.65 * art.dur)))
        locked = lock > 0.98
        spacing = 120
        scroll = (lt * BPM / 60 * spacing) % spacing
        for lane, (name, y) in enumerate((("DECK A", 860), ("DECK B", 1000))):
            d.text((M + 10, y - 50), name, font=font(28), fill=(255, 255, 255, 170))
            d.line([(M + 10, y + 40), (W - M - 10, y + 40)], fill=(255, 255, 255, 60), width=2)
            offset = 0 if lane == 0 else (1 - lock) * spacing * 0.42
            for k in range(-1, 9):
                x = M + 40 + k * spacing - scroll + offset
                if M + 10 < x < W - M - 10:
                    col = YELLOW if (lane == 0 or locked) else (255, 120, 120, 255)
                    d.rounded_rectangle([x - 9, y - 10, x + 9, y + 90], 6, fill=col)
        if locked:
            self._center_text(d, "LOCKED", 1160, YELLOW, 52)
        else:
            self._center_text(d, "DRIFTING", 1160, (255, 120, 120, 255), 44)

    def _dia_camelot(self, img, art, lt):
        d = self._panel(img, 740, 500)
        cx, cy, ro, rm, ri = W / 2, 975, 205, 142, 84
        lit = {k for k, at in (("8A", 0.35), ("7A", 0.9), ("9A", 1.3), ("8B", 1.7)) if lt > at}
        for n in range(12):
            a0 = math.radians(-90 + (n - 7.5) * 30)
            a1 = a0 + math.radians(30)
            for ring, (r_out, r_in), letter in ((0, (ro, rm), "B"), (1, (rm, ri), "A")):
                key = f"{n + 1}{letter}"
                on = key in lit
                fill = YELLOW if on else (255, 255, 255, 30 if ring else 45)
                pts = [(cx + r_out * math.cos(a0 + (a1 - a0) * s / 8), cy + r_out * math.sin(a0 + (a1 - a0) * s / 8))
                       for s in range(9)]
                pts += [(cx + r_in * math.cos(a1 - (a1 - a0) * s / 8), cy + r_in * math.sin(a1 - (a1 - a0) * s / 8))
                        for s in range(9)]
                d.polygon(pts, fill=fill, outline=(10, 10, 12, 255))
                am, rr = (a0 + a1) / 2, (r_out + r_in) / 2
                d.text((cx + rr * math.cos(am), cy + rr * math.sin(am)), key, font=font(24 if ring else 22),
                       fill=BLACK if on else (255, 255, 255, 190), anchor="mm")
        d.ellipse([cx - ri + 6, cy - ri + 6, cx + ri - 6, cy + ri - 6], fill=(8, 8, 10, 255))
        d.text((cx, cy), "KEY", font=font(30), fill=(255, 255, 255, 170), anchor="mm")
        if lt > 1.9:
            self._center_text(d, "SAME NUMBER · ONE STEP · SWAP LETTER", 1210, YELLOW, 30)

    def _dia_meter(self, img, art, lt):
        d = self._panel(img)
        segs, x0, x1, bottom = 18, M + 160, W - M - 160, 1125
        settle = clamp((lt - 0.45 * art.dur) / 0.5)
        level = (0.97 - 0.3 * ease_out_cubic(settle)) - 0.12 * (1 - beat_env(art.start + lt))
        seg_h = (bottom - 790) / segs
        for ch, x in enumerate((x0, (x0 + x1) / 2 + 30)):
            for k in range(segs):
                y = bottom - (k + 1) * seg_h + 4
                on = level * segs > k + (0.4 if ch else 0)
                col = (255, 70, 60, 255) if k >= 15 else (YELLOW if k >= 11 else (240, 240, 240, 255))
                if not on:
                    col = (*col[:3], 40)
                d.rounded_rectangle([x, y, x + 170, y + seg_h - 8], 6, fill=col)
        hot = level * segs > 15
        self._center_text(d, "TOO HOT" if hot else "KEEP IT OUT OF THE RED", 1170,
                          (255, 90, 80, 255) if hot else YELLOW, 40)

    def _dia_quiz(self, img, art, lt):
        if not art.quiz_rows:
            return
        top = max(art.headline_bottom + 70, 760)
        step = art.QUIZ_ROW_H + art.QUIZ_GAP
        q = ease_out_cubic(clamp((lt - 0.3) / 0.3))          # how far the reveal has gone
        for k, looks in enumerate(art.quiz_rows):
            y = top + k * step
            if art.answer < 0:
                p = 1.0 if art.i == 0 else clamp((lt - 0.05 - k * 0.08) / 0.28)   # frame 0 is the thumbnail
                if p > 0:
                    paste(img, looks["ask"], M + 70 * (1 - ease_out_cubic(p)), y, clamp(p * 2))
            elif k == art.answer:
                paste(img, looks["ask"], M, y, 1 - q)
                if q > 0:
                    s = 1 + 0.06 * ease_out_back(clamp((lt - 0.3) / 0.35))
                    card = scaled(looks["right"], s)
                    paste(img, card, W / 2 - card.width / 2, y + (looks["right"].height - card.height) / 2, q)
            else:
                paste(img, looks["ask"], M, y, 1 - q)
                paste(img, looks["wrong"], M, y, 0.6 * q)
        if art.answer < 0 and art.i > 0:
            self._countdown(img, art, lt)

    def _countdown(self, img, art, lt):
        """A 3-2-1 timer ring that drains while the voice counts down."""
        frac = clamp(lt / max(0.6, art.voice_dur))
        n = max(1, 3 - int(frac * 3))
        since = lt - (3 - n) * max(0.6, art.voice_dur) / 3     # time since this number came up
        cx, cy, r = W / 2, 1460, 92
        d = ImageDraw.Draw(img)
        d.ellipse([cx - r - 14, cy - r - 14, cx + r + 14, cy + r + 14], fill=(8, 8, 10, 210))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 55), width=14)
        if frac < 1:
            d.arc([cx - r, cy - r, cx + r, cy + r], -90, -90 + 360 * (1 - frac), fill=YELLOW, width=14)
        digit = scaled(self.digits[n], 1 + 0.3 * (1 - ease_out_cubic(clamp(since / 0.22))))
        paste(img, digit, cx - digit.width / 2, cy - digit.height / 2)


# ---------------------------------------------------------------- assembly

def clips_ready():
    return (CLIP_DIR / "overview.mp4").exists()


def clip_for(action):
    """(clip path, blur it?) for a scene's action. Diagrams sit on a blurred overview shot."""
    path = CLIP_DIR / f"{action}.mp4"
    if action in CLIP_ACTIONS and path.exists():
        return path, False
    return CLIP_DIR / "overview.mp4", action in DIAGRAM_ACTIONS


def render(scenes, stem, out_dir, cfg, follow_line="", share_line=""):
    """Render the reel. Returns the path of the MP4."""
    reels_cfg = cfg.get("reels", {})
    build = ROOT / "build" / stem
    build.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    wavs, voice_durs = [], []
    for i, sc in enumerate(scenes):
        p = build / f"s{i}.wav"
        tts(sc.get("voice", ""), p, reels_cfg)
        wavs.append(p)
        voice_durs.append(wav_seconds(p))
    demos = [sc.get("demo") if sc.get("demo") in DEMOS and i < len(scenes) - 1 else ""
             for i, sc in enumerate(scenes)]
    demo_audio = {name: read_demo(name) for name in set(demos) if name}
    durs = [v + GAP for v in voice_durs]
    for i, name in enumerate(demos):
        if name:        # the line, a beat, the demo on its own, a beat
            durs[i] = voice_durs[i] + DEMO_LEAD + len(demo_audio[name]) / SR + DEMO_TAIL
    durs[-1] += END_HOLD
    starts = [sum(durs[:i]) for i in range(len(durs))]
    total = sum(durs)

    voice_path, music_path, demo_path = build / "voice.wav", build / "music.wav", build / "demo.wav"
    build_voice_track(wavs, durs, voice_path)
    placed = [(starts[i] + voice_durs[i] + DEMO_LEAD, demo_audio[name]) for i, name in enumerate(demos) if name]
    build_music_track(total, starts[1:], music_path,
                      quiet=[(a, a + len(x) / SR) for a, x in placed])
    build_demo_track(total, placed, demo_path)

    overlay = Overlay([SceneArt(sc, i, len(scenes), starts[i], durs[i], voice_durs[i],
                                demo_envelope(demo_audio[demos[i]]) if demos[i] else None)
                       for i, sc in enumerate(scenes)], follow_line, share_line)

    # background: one Blender clip per scene, sped up a little for short scenes so the move lands
    inputs, filters = [], []
    for i, (sc, dur) in enumerate(zip(scenes, durs)):
        path, blurred = clip_for(sc.get("action", "overview"))
        inputs += ["-i", str(path)]
        speed = clamp(dur / 4.5, 0.6, 1.0)
        chain = f"[{i}:v]"
        if dur / speed > 5.9:   # longer than the clip: play it forward, then backward
            chain += f"split[f{i}][r{i}];[r{i}]reverse[rv{i}];[f{i}][rv{i}]concat=n=2:v=1:a=0,"
        chain += f"setpts=PTS*{speed:.3f},trim=duration={dur:.3f},setpts=PTS-STARTPTS,fps={FPS}"
        if blurred:
            chain += ",gblur=sigma=16,eq=brightness=-0.1:saturation=0.6"
        filters.append(chain + f",format=yuv420p[b{i}]")
    k = len(scenes)
    filters.append("".join(f"[b{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=0[bg]")
    filters.append(f"[bg][{k}:v]overlay=0:0:format=auto,format=yuv420p[vout]")
    filters.append(f"[{k + 2}:a]volume=0.45[m];[{k + 1}:a]asplit=2[v1][v2];"
                   f"[m][v2]sidechaincompress=threshold=0.015:ratio=10:attack=10:release=400[md];"
                   f"[{k + 3}:a]volume=0.75[dm];"
                   f"[v1][md][dm]amix=inputs=3:normalize=0,alimiter=limit=0.95[aout]")
    out = out_dir / f"{stem}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", *inputs,
           "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
           "-i", str(voice_path), "-i", str(music_path), "-i", str(demo_path),
           "-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
           "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
           "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", str(out)]
    log_path = build / "ffmpeg.log"
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log)
        try:
            for f in range(int(math.ceil(total * FPS))):
                proc.stdin.write(overlay.frame(f / FPS).tobytes())
            proc.stdin.close()
        except BrokenPipeError:
            pass
        code = proc.wait()
    if code != 0:
        raise RuntimeError("ffmpeg failed: " + log_path.read_text(errors="ignore")[-800:])
    return out
