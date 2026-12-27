"""
Cue Point carousel renderer.

Makes 1080x1350 (4:5) slides on top of 3D stills of the Cue Point controller (assets/stills/, rendered by
blender/build_clips.py --stills), in the same look as the Reels: yellow highlights, callout rings around the
exact control a slide talks about, a progress bar so people swipe, and a yellow rule card to save.

Slide kinds:
  cover    the hook, big, over a hero shot
  step     one move, numbered, with the control circled (or a diagram when the visual is one)
  compare  "instead of" vs "do this"
  rule     the one-line takeaway on a yellow card, with a save / send nudge

Slides are drawn on RGB canvases with ImageDraw in "RGBA" mode, the one combination where Pillow blends
translucent colours instead of punching them into the image.

Only needs Pillow, so it runs on the free GitHub runner in a few seconds.
"""

import json
import math
import pathlib

from PIL import Image, ImageDraw, ImageFilter

import reel
from reel import BLACK, WHITE, YELLOW, font, rounded, text_sprite

ROOT = pathlib.Path(__file__).parent
STILL_DIR = ROOT / "assets" / "stills"
W, H, M = 1080, 1350, 80
KINDS = ("cover", "step", "compare", "rule")
VISUALS = {**reel.CLIP_ACTIONS, **{k: v for k, v in reel.DIAGRAM_ACTIONS.items() if k != "quiz"}}
RED = (255, 92, 80, 255)
DIM = (255, 255, 255, 170)
CARD = (10, 10, 12, 222)
INK_ON_YELLOW = (72, 58, 10)       # a dark olive for small print on the yellow cards


def stills_ready():
    return (STILL_DIR / "overview_b.jpg").exists()


_POINTS = None


def focus_points(name):
    global _POINTS
    if _POINTS is None:
        path = STILL_DIR / "points.json"
        _POINTS = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return _POINTS.get(name, {}).get("focus", [])


def draw(img):
    return ImageDraw.Draw(img, "RGBA")


def put(img, sprite, x, y):
    """Paste an RGBA sprite onto the RGB slide, blending by its alpha (clips at the edges)."""
    img.paste(sprite, (int(round(x)), int(round(y))), sprite)


# ---------------------------------------------------------------- text

def _tokens(text):
    """'Cut the *low* first' -> [(word, highlighted?)]. *one* or *two words* turn yellow."""
    out, emph = [], False
    for raw in text.split():
        if raw.startswith("*"):
            emph = True
        word = raw.replace("*", "")
        if word:
            out.append((word, emph))
        if "*" in raw[1:]:
            emph = False
    return out


def headline(img, text, x, y, max_w, sizes=(112, 100, 90, 80, 72), max_lines=4, color=WHITE, measure=False):
    """Big bold words with a soft shadow, *highlights* in yellow. Returns the y just below the text.
    measure=True only works out where it would end."""
    toks = _tokens(text)
    if not toks:
        return y
    for size in sizes:
        f = font(size)
        space = f.getlength(" ")
        lines, line, width = [], [], 0.0
        for word, e in toks:
            wl = f.getlength(word)
            if line and width + space + wl > max_w:
                lines.append(line)
                line, width = [], 0.0
            line.append((word, e, wl))
            width += (space if len(line) > 1 else 0) + wl
        if line:
            lines.append(line)
        if len(lines) <= max_lines:
            break
    lh = int(size * 1.13)
    if not measure:
        for k, line in enumerate(lines):
            cx = x
            for word, e, wl in line:
                spr, origin = text_sprite(word, f, YELLOW if e else color)
                put(img, spr, cx - origin[0], y + k * lh - origin[1])
                cx += wl + space
    return y + lh * (len(lines) - 1) + size + 6


def wrap(text, f, max_w):
    lines, line = [], ""
    for word in text.replace("*", "").split():
        test = f"{line} {word}".strip()
        if f.getlength(test) <= max_w or not line:
            line = test
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


# ---------------------------------------------------------------- backgrounds

def still(name, variant="b"):
    path = STILL_DIR / f"{name}_{variant}.jpg"
    if not path.exists():
        path = STILL_DIR / "overview_b.jpg"
    return Image.open(path).convert("RGB").resize((W, H))


_MASKS = {}


def shade(img, until, fade=260, alpha=238, bottom=520, bottom_alpha=235):
    """Solid dark behind the title area (down to `until`), fading out below it, plus a dark fade at the
    bottom for the body card, so text never fights a bright part of the shot."""
    key = (int(until) // 8, fade, alpha, bottom, bottom_alpha)
    if key not in _MASKS:
        g = Image.new("L", (1, H), 0)
        for y in range(H):
            if y <= until:
                a = alpha
            elif y < until + fade:
                a = alpha * (1 - (y - until) / fade) ** 1.4
            else:
                a = 0
            if bottom and y > H - bottom:
                a = max(a, bottom_alpha * ((y - (H - bottom)) / bottom) ** 1.25)
            g.putpixel((0, y), int(a))
        _MASKS[key] = g.resize((W, H))
    img.paste((0, 0, 0), (0, 0, W, H), _MASKS[key])


def backdrop(name, variant="b", dim=150, blur=16):
    """A blurred, darkened shot for text-heavy slides."""
    img = still(name, variant).filter(ImageFilter.GaussianBlur(blur))
    return Image.blend(img, Image.new("RGB", (W, H), (0, 0, 0)), dim / 255)


# ---------------------------------------------------------------- pieces

def top_bar(img, i, n):
    d = draw(img)
    d.rounded_rectangle([M, 58, M + 22, 80], 5, fill=YELLOW)
    d.text((M + 36, 69), "CUE POINT", font=font(30), fill=WHITE, anchor="lm")
    d.text((W - M, 69), f"{i} / {n}", font=font(30), fill=DIM, anchor="rm")
    gap = 10
    seg = (W - 2 * M - gap * (n - 1)) / n
    for k in range(n):
        x0 = M + k * (seg + gap)
        d.rounded_rectangle([x0, 106, x0 + seg, 114], 4, fill=YELLOW if k < i else (255, 255, 255, 60))


def body_card(img, text, bottom=H - M, size=38, max_lines=5):
    """Body text on a dark rounded card at the bottom. Returns the card's top (or `bottom` if no text)."""
    text = (text or "").strip()
    if not text:
        return bottom
    f = font(size, False)
    lines = wrap(text, f, W - 2 * M - 84)[:max_lines]
    lh = int(size * 1.38)
    h = 64 + lh * len(lines)
    card = rounded((W - 2 * M, h), 30, CARD)
    put(img, card, M, bottom - h)
    d = draw(img)
    d.rounded_rectangle([M, bottom - h, W - M - 1, bottom - 1], 30, outline=(255, 255, 255, 45), width=2)
    for k, ln in enumerate(lines):
        d.text((M + 42, bottom - h + 32 + k * lh), ln, font=f, fill=(255, 255, 255, 240), anchor="la")
    return bottom - h


def rings(img, groups):
    """Glowing yellow rings around the controls; one pill around a group (like a row of pads)."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    boxes = []
    for g in groups:
        if not g:
            continue
        pad = max(p[2] for p in g) + 8
        box = [min(p[0] for p in g) - pad, min(p[1] for p in g) - pad,
               max(p[0] for p in g) + pad, max(p[1] for p in g) + pad]
        if len(g) == 1:
            d.ellipse(box, outline=YELLOW, width=7)
        else:
            d.rounded_rectangle(box, (box[3] - box[1]) / 2, outline=YELLOW, width=7)
        boxes.append(box)
    if boxes:
        glow = layer.filter(ImageFilter.GaussianBlur(14))
        put(img, glow, 0, 0)
        put(img, glow, 0, 0)
        put(img, layer, 0, 0)
    return boxes


def label_chip(img, boxes, text, ceiling, floor):
    """A yellow chip naming the circled control, joined to each ring by a short line."""
    text = (text or "").strip().upper()[:24]
    if not text or not boxes:
        return
    f = font(36)
    cw, ch = int(f.getlength(text) + 60), 68
    x0, x1 = min(b[0] for b in boxes), max(b[2] for b in boxes)
    y0, y1 = min(b[1] for b in boxes), max(b[3] for b in boxes)
    cx = (x0 + x1) / 2
    left = min(max(cx - cw / 2, M), W - M - cw)
    if y1 + 36 + ch <= floor:
        top, below = y1 + 36, True
    elif y0 - 36 - ch >= ceiling:
        top, below = y0 - 36 - ch, False
    else:
        return
    d = draw(img)
    for b in boxes:
        bx = (b[0] + b[2]) / 2
        start = (bx, b[3]) if below else (bx, b[1])
        end = (min(max(bx, left + 30), left + cw - 30), top if below else top + ch)
        d.line([start, end], fill=YELLOW, width=4)
    d.rounded_rectangle([left, top, left + cw, top + ch], ch / 2, fill=YELLOW)
    d.text((left + cw / 2, top + ch / 2), text, font=f, fill=BLACK, anchor="mm")


def number_badge(img, n, x, y, size=104):
    d = draw(img)
    d.rounded_rectangle([x, y, x + size, y + size], 26, fill=YELLOW)
    d.text((x + size / 2, y + size / 2 + 2), str(n), font=font(66), fill=BLACK, anchor="mm")


def _bookmark(d, x, y, s, fill):
    d.polygon([(x, y), (x + s * 0.7, y), (x + s * 0.7, y + s), (x + s * 0.35, y + s * 0.72), (x, y + s)], fill=fill)


def _plane(d, x, y, s, fill):
    d.polygon([(x, y + s * 0.45), (x + s, y), (x + s * 0.62, y + s), (x + s * 0.45, y + s * 0.6)], fill=fill)


def _cross(d, cx, cy, r, fill, width=9):
    d.line([(cx - r, cy - r), (cx + r, cy + r)], fill=fill, width=width)
    d.line([(cx - r, cy + r), (cx + r, cy - r)], fill=fill, width=width)


def _check(d, cx, cy, r, fill, width=10):
    d.line([(cx - r, cy), (cx - r * 0.3, cy + r * 0.7), (cx + r, cy - r * 0.7)], fill=fill, width=width,
           joint="curve")


# ---------------------------------------------------------------- diagrams (static versions of the Reel ones)

def _panel(img, top, bottom):
    d = draw(img)
    d.rounded_rectangle([M, top, W - M, bottom], 34, fill=(8, 8, 10, 225), outline=(255, 255, 255, 40), width=2)
    return d


def dia_phrase(img, top, bottom):
    d = _panel(img, top, bottom)
    d.text((W / 2, top + 52), "1 PHRASE = 8 BARS = 32 BEATS", font=font(34), fill=DIM, anchor="mm")
    bw, bh, gx = 200, 108, 16
    x_start = (W - (4 * bw + 3 * gx)) / 2
    for bar in range(8):
        row, col = divmod(bar, 4)
        x0, y0 = x_start + col * (bw + gx), top + 100 + row * (bh + 20)
        d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], 18, fill=(255, 255, 255, 26))
        d.text((x0 + 16, y0 + 14), f"BAR {bar + 1}", font=font(24), fill=(255, 255, 255, 150))
        for k in range(4):
            bx = x0 + 20 + k * 43
            d.rounded_rectangle([bx, y0 + 56, bx + 31, y0 + 92], 7, fill=YELLOW if k == 0 else (245, 197, 24, 150))
    y = top + 100 + 2 * (bh + 20) + 14
    d.rounded_rectangle([M + 60, y, W - M - 60, y + 74], 37, fill=YELLOW)
    d.text((W / 2, y + 37), "NEXT TRACK COMES IN HERE", font=font(36), fill=BLACK, anchor="mm")


def dia_beatgrid(img, top, bottom):
    d = _panel(img, top, bottom)
    spacing = 118
    lanes = (("DECK A", 0, YELLOW), ("DECK B  ·  DRIFTING", 0.42, RED), ("DECK B  ·  LOCKED", 0, YELLOW))
    for lane, (name, off, col) in enumerate(lanes):
        y = top + 92 + lane * 150
        d.text((M + 40, y - 34), name, font=font(28), fill=col if lane else DIM)
        d.line([(M + 40, y + 56), (W - M - 40, y + 56)], fill=(255, 255, 255, 60), width=2)
        for k in range(8):
            x = M + 80 + k * spacing + off * spacing
            if x < W - M - 40:
                d.rounded_rectangle([x - 9, y, x + 9, y + 80], 6, fill=col)


def dia_camelot(img, top, bottom):
    d = _panel(img, top, bottom)
    cx, cy = W / 2, (top + bottom) / 2 - 20
    ro, rm, ri = 215, 150, 88
    lit = {"8A", "7A", "9A", "8B"}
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
    d.text((cx, cy), "8A", font=font(40), fill=YELLOW, anchor="mm")
    d.text((W / 2, bottom - 44), "SAME NUMBER · ONE STEP · SWAP LETTER", font=font(30), fill=YELLOW, anchor="mm")


def dia_meter(img, top, bottom):
    d = _panel(img, top, bottom)
    segs, seg_h = 16, (bottom - top - 190) / 16
    for col, (title, level, tcol) in enumerate((("TOO HOT", 16, RED), ("HEADROOM", 12, YELLOW))):
        x = M + 120 + col * 440
        base = bottom - 110
        for k in range(segs):
            y = base - (k + 1) * seg_h
            c = (255, 70, 60, 255) if k >= 13 else (YELLOW if k >= 10 else (240, 240, 240, 255))
            if k >= level:
                c = (*c[:3], 38)
            d.rounded_rectangle([x, y + 4, x + 160, y + seg_h - 4], 6, fill=c)
        d.text((x + 80, bottom - 62), title, font=font(36), fill=tcol, anchor="mm")
    d.text((W / 2, top + 50), "PEAK HERE, NOT THERE", font=font(32), fill=DIM, anchor="mm")


DIAGRAMS = {"phrase": dia_phrase, "beatgrid": dia_beatgrid, "camelot": dia_camelot, "meter": dia_meter}
DIAGRAM_HEIGHT = {"phrase": 480, "beatgrid": 520, "camelot": 590, "meter": 560}


# ---------------------------------------------------------------- slides

def slide_cover(s, i, n, variant):
    visual = s["visual"] if s["visual"] in reel.CLIP_ACTIONS else "overview"
    img = still(visual, variant)
    kicker = (s.get("label") or "").strip().upper()[:26]
    y = 178 + (86 if kicker else 0)
    sizes = (118, 106, 96, 86, 78)
    text_bottom = headline(img, s["title"], M, y, W - 2 * M, sizes=sizes, measure=True)
    body_lines = wrap(s.get("body", ""), font(40, False), W - 2 * M)[:3]
    if body_lines:
        text_bottom += 22 + 54 * len(body_lines)
    shade(img, text_bottom - 40, fade=300, bottom=300, bottom_alpha=170)
    top_bar(img, i, n)
    d = draw(img)
    if kicker:
        f = font(32)
        w = int(f.getlength(kicker)) + 48
        d.rounded_rectangle([M, 178, M + w, 234], 28, outline=YELLOW, width=3)
        d.text((M + w / 2, 206), kicker, font=f, fill=YELLOW, anchor="mm")
    y = headline(img, s["title"], M, y, W - 2 * M, sizes=sizes)
    d = draw(img)
    for k, ln in enumerate(body_lines):
        d.text((M, y + 22 + k * 54), ln, font=font(40, False), fill=(255, 255, 255, 228), anchor="la")
    # swipe nudge
    f = font(34)
    w = int(f.getlength("SWIPE")) + 140
    x0, y0 = W - M - w, H - M - 70
    d.rounded_rectangle([x0, y0, x0 + w, y0 + 70], 35, fill=YELLOW)
    d.text((x0 + 34, y0 + 35), "SWIPE", font=f, fill=BLACK, anchor="lm")
    ax = x0 + w - 44
    d.polygon([(ax - 6, y0 + 22), (ax + 18, y0 + 35), (ax - 6, y0 + 48)], fill=BLACK)
    d.line([(ax - 30, y0 + 35), (ax + 2, y0 + 35)], fill=BLACK, width=7)
    return img


def slide_step(s, i, n, variant, number):
    visual = s["visual"]
    diagram = visual in DIAGRAMS
    img = backdrop("overview", "a", dim=130, blur=20) if diagram else still(visual, variant)
    tx, sizes = M + 134, (68, 60, 54, 48)
    title_bottom = max(headline(img, s["title"], tx, 166, W - M - tx, sizes=sizes, max_lines=3, measure=True), 270)
    if not diagram:
        shade(img, title_bottom)
    top_bar(img, i, n)
    number_badge(img, number, M, 160)
    headline(img, s["title"], tx, 166, W - M - tx, sizes=sizes, max_lines=3)
    card_top = body_card(img, s.get("body", ""))
    if diagram:
        lo, hi = title_bottom + 36, card_top - 36
        h = min(DIAGRAM_HEIGHT[visual], hi - lo)
        top = lo + (hi - lo - h) / 2
        DIAGRAMS[visual](img, top, top + h)
    else:
        boxes = rings(img, focus_points(f"{visual}_{variant}"))
        label_chip(img, boxes, s.get("label", ""), ceiling=title_bottom + 20, floor=card_top - 24)
    return img


def slide_compare(s, i, n, variant):
    visual = s["visual"] if s["visual"] in reel.CLIP_ACTIONS else "overview"
    img = backdrop(visual, variant, dim=165)
    top_bar(img, i, n)
    title_bottom = headline(img, s["title"], M, 170, W - 2 * M, sizes=(80, 72, 64, 56), max_lines=3)
    cards = (("INSTEAD OF", s.get("wrong", ""), False), ("DO THIS", s.get("right", ""), True))
    f, tag_f, bf = font(50), font(30), font(36, False)
    body_lines = wrap(s.get("body", ""), bf, W - 2 * M)[:3]
    wrapped = [wrap(text or "", f, W - 2 * M - 190)[:4] or [""] for _, text, _ in cards]
    block = sum(116 + 64 * len(ls) for ls in wrapped) + 40 + (30 + 50 * len(body_lines) if body_lines else 0)
    y = title_bottom + max(50, (H - M - title_bottom - block) / 2)
    d = draw(img)
    for (tag, _, good), lines in zip(cards, wrapped):
        h = 116 + 64 * len(lines)
        box = [M, y, W - M, y + h]
        if good:
            d.rounded_rectangle(box, 32, fill=YELLOW)
        else:
            d.rounded_rectangle(box, 32, fill=(28, 12, 14, 235), outline=RED, width=4)
        icx, icy = M + 74, y + h / 2
        d.ellipse([icx - 42, icy - 42, icx + 42, icy + 42], fill=BLACK if good else RED)
        (_check if good else _cross)(d, icx, icy, 18, YELLOW if good else WHITE)
        d.text((M + 150, y + 36), tag, font=tag_f, fill=INK_ON_YELLOW if good else RED, anchor="la")
        for k, ln in enumerate(lines):
            d.text((M + 150, y + 82 + k * 64), ln, font=f, fill=BLACK if good else WHITE, anchor="la")
        y += h + 40
    for k, ln in enumerate(body_lines):
        d.text((M, y + 10 + k * 50), ln, font=bf, fill=(255, 255, 255, 215), anchor="la")
    return img


def slide_rule(s, i, n, variant):
    visual = s["visual"] if s["visual"] in reel.CLIP_ACTIONS else "overview"
    img = backdrop(visual, variant, dim=150)
    top_bar(img, i, n)
    rule_f, body_f = font(84), font(36, False)
    rule_lines = wrap(s["title"], rule_f, W - 2 * M - 100)
    while len(rule_lines) > 5 and rule_f.size > 56:
        rule_f = font(rule_f.size - 8)
        rule_lines = wrap(s["title"], rule_f, W - 2 * M - 100)
    body_lines = wrap(s.get("body", ""), body_f, W - 2 * M - 100)[:3]
    lh = int(rule_f.size * 1.16)
    h = 150 + lh * len(rule_lines) + (40 + 50 * len(body_lines) if body_lines else 0)
    top = max(170, (H - h) / 2 - 90)
    d = draw(img)
    d.rounded_rectangle([M, top, W - M, top + h], 36, fill=YELLOW)
    d.text((M + 50, top + 58), "THE RULE", font=font(30), fill=INK_ON_YELLOW, anchor="lm")
    for k, ln in enumerate(rule_lines):
        d.text((M + 50, top + 106 + k * lh), ln, font=rule_f, fill=BLACK, anchor="la")
    by = top + 106 + lh * len(rule_lines) + 30
    for k, ln in enumerate(body_lines):
        d.text((M + 50, by + k * 50), ln, font=body_f, fill=(40, 32, 6), anchor="la")
    # save / send nudge under the card
    y = top + h + 60
    f = font(36)
    _bookmark(d, M + 6, y, 44, YELLOW)
    d.text((M + 66, y + 22), "Save it for your next session", font=f, fill=WHITE, anchor="lm")
    _plane(d, M, y + 86, 50, YELLOW)
    d.text((M + 66, y + 108), "Send it to your DJ friend", font=f, fill=WHITE, anchor="lm")
    d.text((W / 2, H - 70), "@cuepoint.daily", font=font(30), fill=DIM, anchor="mm")
    return img


def clean(slides, max_slides=8):
    """Make whatever the model sent safe to draw: known kinds and visuals, a cover first, a rule last."""
    out = []
    for raw in slides[:max_slides]:
        s = {k: str(raw.get(k, "") or "") for k in ("kind", "title", "body", "visual", "label", "wrong", "right")}
        s["kind"] = s["kind"] if s["kind"] in KINDS else "step"
        s["visual"] = s["visual"] if s["visual"] in VISUALS else "overview"
        if s["title"].strip() or s["body"].strip():
            out.append(s)
    if out:
        out[0]["kind"] = "cover"
    if len(out) > 1 and out[-1]["kind"] not in ("rule", "compare"):
        out[-1]["kind"] = "rule"
    return out


def render(slides, stem, out_dir):
    """Draw the slides as JPEGs in out_dir (Instagram's API only takes JPEG). Returns their paths."""
    out_dir.mkdir(exist_ok=True)
    n, used, number, paths = len(slides), {}, 0, []
    for i, s in enumerate(slides, 1):
        visual = s["visual"]
        used[visual] = used.get(visual, 0) + 1
        variant = "b" if used[visual] % 2 else "a"     # the same shot twice in a row would look lazy
        if s["kind"] == "cover":
            img = slide_cover(s, i, n, variant)
        elif s["kind"] == "compare":
            img = slide_compare(s, i, n, variant)
        elif s["kind"] == "rule":
            img = slide_rule(s, i, n, variant)
        else:
            number += 1
            img = slide_step(s, i, n, variant, number)
        path = out_dir / f"{stem}_{i}.jpg"
        img.save(path, "JPEG", quality=92)
        paths.append(path)
    return paths
