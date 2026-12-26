"""
Autonomous Instagram agent.

Every day it:
  1. Checks its budget. Out of daily money -> sleeps. Out of monthly money -> "dead" until next month.
  2. Pulls engagement for its recent posts from Instagram and scores them (its reward).
  3. Reads its scoreboard + its own lessons, updates the lessons, and designs a new post.
  4. Renders the post as images, then publishes it to Instagram.

Commands (the GitHub workflow runs these in order):
    python agent.py plan      # think + make today's images
    python agent.py publish   # post them (images must be online first)
    python agent.py status    # print budget, followers, best posts
"""

import datetime
import json
import os
import pathlib
import subprocess
import sys
import time
import wave

import requests
from PIL import Image, ImageDraw, ImageFont

import carousel
import reel

ROOT = pathlib.Path(__file__).parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_PATH = ROOT / "state.json"
QUEUE_PATH = ROOT / "queue.json"
IMG_DIR = ROOT / "images"
# Instagram API with Facebook Login (Page: Cue Point DJ Tips)
GRAPH = f"https://graph.facebook.com/{CONFIG.get('graph_api_version', 'v21.0')}"
IG_USER_ID = os.environ.get("IG_USER_ID", "")
IG_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "")


# ---------------------------------------------------------------- state & budget

def load_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"spend": {}, "posts": [], "lessons": [], "followers": {}, "pending": None}


def save_state(s):
    STATE_PATH.write_text(json.dumps(s, indent=2), encoding="utf-8")


def today():
    return datetime.date.today().isoformat()


def spent_today(s):
    return s["spend"].get(today(), 0.0)


def spent_month(s):
    month = today()[:7]
    return sum(v for k, v in s["spend"].items() if k.startswith(month))


def alive(s):
    if spent_month(s) >= CONFIG["monthly_budget_usd"]:
        print(f"DEAD: spent ${spent_month(s):.2f} of ${CONFIG['monthly_budget_usd']} this month. "
              f"Comes back to life on the 1st.")
        return False
    if spent_today(s) >= CONFIG["daily_budget_usd"]:
        print(f"Asleep: today's ${CONFIG['daily_budget_usd']} is used up.")
        return False
    return True


def cost_of(input_tokens, output_tokens):
    p = CONFIG["price_per_million_tokens"]
    return input_tokens / 1e6 * p["input"] + output_tokens / 1e6 * p["output"]


# ---------------------------------------------------------------- instagram

def graph_get(path, **params):
    params["access_token"] = IG_TOKEN
    data = requests.get(f"{GRAPH}/{path}", params=params, timeout=30).json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", data["error"]))
    return data


def graph_post(path, **params):
    params["access_token"] = IG_TOKEN
    data = requests.post(f"{GRAPH}/{path}", data=params, timeout=60).json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", data["error"]))
    return data


def wait_until_ready(container_id, tries=30, every=5):
    for _ in range(tries):
        status = graph_get(container_id, fields="status_code").get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise RuntimeError(f"Instagram couldn't process container {container_id}")
        time.sleep(every)
    raise RuntimeError(f"Container {container_id} never finished processing")


def reward(m):
    """The agent's reward: weighted engagement. Tune weights in config.json."""
    w = CONFIG["reward_weights"]
    return round(sum(m.get(k, 0) * w.get(k, 0) for k in w), 2)


def update_scores(s):
    try:
        s["followers"][today()] = graph_get(IG_USER_ID, fields="followers_count")["followers_count"]
    except Exception as e:
        print("Couldn't read followers:", e)

    # Instagram limits how many API calls the app can make per hour, so re-check each post at most
    # once every 20 hours, and stop once it's 10 days old (by then its numbers are final).
    cutoff = datetime.date.today() - datetime.timedelta(days=10)
    for p in s["posts"]:
        if not p.get("media_id") or datetime.date.fromisoformat(p["date"]) < cutoff:
            continue
        if time.time() - p.get("scored_at", 0) < 20 * 3600:
            continue
        try:
            m = graph_get(p["media_id"], fields="like_count,comments_count,permalink")
            metrics = {"likes": m.get("like_count", 0), "comments": m.get("comments_count", 0)}
            try:
                ins = graph_get(f"{p['media_id']}/insights", metric="reach,saved,shares")
                for item in ins.get("data", []):
                    metrics[item["name"]] = item["values"][0]["value"]
            except Exception as e:
                print(f"Insights unavailable for {p['media_id']}: {e}")
            p["metrics"] = metrics
            p["permalink"] = m.get("permalink")
            p["score"] = reward(metrics)
            p["scored_at"] = time.time()
        except Exception as e:
            print(f"Couldn't score {p['media_id']}: {e}")


# ---------------------------------------------------------------- the brain

def scoreboard(s):
    mature_cutoff = datetime.date.today() - datetime.timedelta(days=2)
    scored = [p for p in s["posts"] if "score" in p and datetime.date.fromisoformat(p["date"]) <= mature_cutoff]
    scored.sort(key=lambda p: p["score"], reverse=True)

    def line(p):
        first = (p.get("slides") or p.get("scenes") or [{}])[0]
        hook = first.get("title") or first.get("text") or ""
        return (f"- {p['date']} | {p.get('format')} | theme: {p.get('theme')} | "
                f"hook: {hook!r} | SCORE {p['score']} | "
                f"{p.get('metrics')} | was testing: {p.get('hypothesis')}")

    parts = []
    if scored:
        parts.append("BEST POSTS:\n" + "\n".join(line(p) for p in scored[:8]))
        parts.append("WORST POSTS:\n" + "\n".join(line(p) for p in scored[-5:]))
    else:
        parts.append("No scored posts yet. You are just starting: explore different formats and themes.")
    recent = s["posts"][-10:]
    if recent:
        parts.append("LAST 10 POSTS (don't repeat these):\n" +
                     "\n".join(f"- {p['date']}: {p.get('theme')}" for p in recent))
    if s["followers"]:
        days = sorted(s["followers"])
        parts.append(f"FOLLOWERS: {s['followers'][days[0]]} on {days[0]} -> "
                     f"{s['followers'][days[-1]]} on {days[-1]}")
    return "\n\n".join(parts)


def reel_format():
    visuals = "\n".join(f"    {k}: {v}" for k, v in reel.ACTIONS.items())
    return f"""THE FORMAT: every post is a Reel, a 20-30 second animated lesson with a voiceover and a light house beat.
Each scene plays over a 3D animation of the Cue Point controller (or a 2D diagram) that you pick with "action":
{visuals}
- 4-7 scenes. "text" = big on-screen words, max ~10. Wrap the 1-2 words that matter in *asterisks* to
  highlight them in yellow. "voice" = what the narrator says over it: 1-2 spoken sentences, max ~25 words.
  Total voiceover ~60-80 words. "label" = up to 3 words naming the control in the shot (like "LOW EQ"),
  or "" when there's nothing to point at. Pick the action that shows what the voice is talking about.
- Scene 1 is the hook and the thumbnail: say the payoff in the first 2 seconds. The last scene is the one-line
  rule, shown on a yellow card.
- Write the voice like a real DJ talking to a friend: contractions, short sentences, nothing to read aloud
  that's a symbol or hashtag. Many people watch muted, so the on-screen text must make sense alone.
Return ONLY a JSON object, no other text:
{{"lessons": ["..."],
  "post": {{"theme": "...", "scenes": [{{"text": "...", "voice": "...", "action": "...", "label": "..."}}],
           "caption": "...", "hashtags": ["#..."], "hypothesis": "what this post tests"}}}}"""


def reel_schema():
    scene = {"type": "object", "additionalProperties": False,
             "required": ["text", "voice", "action", "label"],
             "properties": {"text": {"type": "string"}, "voice": {"type": "string"},
                            "action": {"type": "string", "enum": list(reel.ACTIONS)},
                            "label": {"type": "string"}}}
    post = {"type": "object", "additionalProperties": False,
            "required": ["theme", "scenes", "caption", "hashtags", "hypothesis"],
            "properties": {"theme": {"type": "string"}, "scenes": {"type": "array", "items": scene},
                           "caption": {"type": "string"},
                           "hashtags": {"type": "array", "items": {"type": "string"}},
                           "hypothesis": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["lessons", "post"],
            "properties": {"lessons": {"type": "array", "items": {"type": "string"}}, "post": post}}


CAROUSEL_CONCEPTS = [
    "Copy these settings: the exact knob and fader positions for one move, slide by slide",
    "Spot the mistake: the cover asks what's wrong, the next slides circle it, then show the fix",
    "One transition, slide by slide: each slide is one move in a real blend and when to do it (bar 1, bar 9...)",
    "Myth vs truth: a common beginner belief and what actually works (compare slides)",
    "The 60-second fix: one common problem (muddy, clipping, drifting, a key clash) and how to fix it fast",
    "Before your first gig: a short checklist people will want to save",
    "Controller anatomy: one section beginners ignore and what each part is for",
]


def carousel_format():
    visuals = "\n".join(f"    {k}: {v}" for k, v in carousel.VISUALS.items())
    concepts = "\n".join(f"  - {c}" for c in CAROUSEL_CONCEPTS)
    n = CONFIG.get("carousels", {}).get("max_slides", 8)
    return f"""THE FORMAT: a carousel of 5-{n} swipeable 4:5 slides drawn over 3D renders of the Cue Point controller.
Carousels get SAVED and SENT, so make it something a DJ would keep: concrete settings, counts and moves, not
general advice. Pick one concept you haven't used lately (or a better one of your own):
{concepts}
Slide kinds:
  cover    slide 1, the hook. "title" max ~8 words; wrap the payoff word in *asterisks* to make it yellow.
           "label" = a 1-3 word tag shown above it, like "COPY THIS" or "60-SECOND FIX". "body" = optional
           one-line promise.
  step     one move per slide (numbered for you). "title" max ~7 words with one *highlight*. "body" max ~28
           words with the exact how: which control, how far, on which bar. "label" names the circled control
           in 1-3 words, like "LOW EQ" ("" on a diagram).
  compare  "title" max ~6 words. "wrong" and "right" max ~12 words each: what people do vs what to do instead.
  rule     the LAST slide: "title" = the one-line rule, max ~10 words, no asterisks. "body" optional, one line.
Every slide picks a "visual": a 3D shot (its control gets circled in yellow) or a 2D diagram:
{visuals}
Match the visual to what the slide is about and vary it from slide to slide. Fill unused fields with "".
Return ONLY a JSON object, no other text:
{{"lessons": ["..."],
  "post": {{"theme": "...", "concept": "...",
           "slides": [{{"kind": "...", "title": "...", "body": "...", "visual": "...", "label": "...",
                       "wrong": "...", "right": "..."}}],
           "caption": "...", "hashtags": ["#..."], "hypothesis": "what this post tests"}}}}"""


def carousel_schema():
    text = {"type": "string"}
    slide = {"type": "object", "additionalProperties": False,
             "required": ["kind", "title", "body", "visual", "label", "wrong", "right"],
             "properties": {"kind": {"type": "string", "enum": list(carousel.KINDS)},
                            "title": text, "body": text,
                            "visual": {"type": "string", "enum": list(carousel.VISUALS)},
                            "label": text, "wrong": text, "right": text}}
    post = {"type": "object", "additionalProperties": False,
            "required": ["theme", "concept", "slides", "caption", "hashtags", "hypothesis"],
            "properties": {"theme": text, "concept": text, "slides": {"type": "array", "items": slide},
                           "caption": text, "hashtags": {"type": "array", "items": text},
                           "hypothesis": text}}
    return {"type": "object", "additionalProperties": False, "required": ["lessons", "post"],
            "properties": {"lessons": {"type": "array", "items": text}, "post": post}}


def call_claude(system, user, schema):
    """One request to the model in config.json, with server-side refusal fallbacks when they're turned on."""
    import anthropic

    client = anthropic.Anthropic()
    params = {"model": CONFIG["model"], "max_tokens": CONFIG["max_output_tokens"], "system": system,
              "messages": [{"role": "user", "content": user}]}
    oc = {}
    if CONFIG.get("effort"):
        oc["effort"] = CONFIG["effort"]
    if schema:
        oc["format"] = {"type": "json_schema", "schema": schema}
    extra = {"output_config": oc} if oc else {}
    fallbacks = CONFIG.get("fallbacks")
    try:
        if not fallbacks:
            return client.messages.create(**params, **extra)
        try:
            return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks=fallbacks,
                                               **params, **extra)
        except TypeError:   # an older SDK that doesn't know these parameters yet
            return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                               extra_body={"fallbacks": fallbacks, **extra}, **params)
    except anthropic.BadRequestError as e:
        # Don't lose the post over an optional feature: retry as a plain request (the prompt asks for JSON too).
        print(f"Request rejected ({e}); retrying without fallbacks or a JSON schema.")
        plain = {"output_config": {"effort": oc["effort"]}} if oc.get("effort") else {}
        return client.messages.create(**params, **plain)


def usage_cost(resp):
    """Every attempt is billed, including one a fallback model finished; price them all at our (highest) rate."""
    iterations = getattr(resp.usage, "iterations", None) or []
    if iterations:
        return sum(cost_of(getattr(i, "input_tokens", 0) or 0, getattr(i, "output_tokens", 0) or 0)
                   for i in iterations)
    return cost_of(resp.usage.input_tokens, resp.usage.output_tokens)


def think(s, kind="reel"):
    a = CONFIG["account"]
    system = f"""You are an autonomous agent that fully runs one Instagram account and is trying to grow it.
Your reward is engagement on your posts: score = {json.dumps(CONFIG['reward_weights'])} (metric x weight, summed).
Higher score = better. You learn by studying which of your past posts scored high or low.

ACCOUNT
Niche: {a['niche']}
Audience: {a['audience']}
Voice: {a['voice']}
Never: {a['never']}

HOW YOU WORK
- Look at the evidence. Keep a short list of lessons (max 12) about what works and what doesn't FOR THIS ACCOUNT.
  Only keep lessons the scores support; drop ones the data contradicts or that no longer apply.
- About 70% of the time, build on what's working. About 30% of the time, test something new. Say what you're testing.
- Never invent fake stats, quotes or claims. No engagement bait like "comment YES".

{reel_format() if kind == "reel" else carousel_format()}"""

    user = f"Today is {today()}.\n\nYOUR CURRENT LESSONS:\n" + \
           ("\n".join(f"- {l}" for l in s["lessons"]) or "(none yet)") + \
           f"\n\n{scoreboard(s)}\n\n"
    if kind == "reel":
        user += ("Note: every Reel now has 3D controller animation, so lessons about the old plain formats "
                 "are history. Reels before 2026-12-25 were plain text on black.\n\n")
    else:
        recent = [p["concept"] for p in s["posts"] if p.get("concept")][-5:]
        user += ("Note: this slot is a CAROUSEL in the new 3D design. Reels still go out three times a day "
                 "separately. The old carousels and single images were plain white text on black and reached "
                 "about 1 account each, so judge this format fresh rather than by those.\n"
                 f"Recent carousel concepts (pick a different one): {'; '.join(recent) or 'none yet'}\n\n")
    user += "Update your lessons, then design today's post."

    schema = reel_schema() if kind == "reel" else carousel_schema()
    for attempt in (1, 2):
        # Hard spending limit: refuse to make a call that could push past today's budget.
        worst_case = cost_of((len(system) + len(user)) / 3, CONFIG["max_output_tokens"])
        if spent_today(s) + worst_case > CONFIG["daily_budget_usd"] or \
           spent_month(s) + worst_case > CONFIG["monthly_budget_usd"]:
            print(f"Skipping: this call could cost up to ${worst_case:.3f}, which would go over budget.")
            return None
        resp = call_claude(system, user, schema)
        cost = usage_cost(resp)
        s["spend"][today()] = round(spent_today(s) + cost, 6)
        save_state(s)   # record the spend right away, even if something later fails
        print(f"Thinking cost ${cost:.4f} ({resp.model}). "
              f"Spent today ${spent_today(s):.4f}, this month ${spent_month(s):.4f}")
        if resp.stop_reason == "refusal":
            print("The model declined this request:", getattr(resp, "stop_details", None))
            return None
        if resp.stop_reason != "end_turn":
            print(f"No usable answer (stop reason: {resp.stop_reason}). Attempt {attempt} of 2.")
            continue
        text = next((b.text for b in reversed(resp.content) if b.type == "text"), "")
        try:
            return json.loads(text[text.find("{"): text.rfind("}") + 1])
        except json.JSONDecodeError as e:
            print(f"Couldn't read the answer as JSON ({e}). Attempt {attempt} of 2.")
    return None


# ---------------------------------------------------------------- images

def font(size, bold=False):
    names = (["DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"] if bold
             else ["DejaVuSans.ttf", "Arial.ttf", "arial.ttf"])
    folders = ["/usr/share/fonts/truetype/dejavu", "/Library/Fonts",
               "/System/Library/Fonts/Supplemental", "C:/Windows/Fonts"]
    for folder in folders:
        for name in names:
            path = os.path.join(folder, name)
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def wrap(draw, text, fnt, max_width):
    lines, line = [], ""
    for word in text.split():
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=fnt) <= max_width:
            line = test
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def render(slides, stem):
    IMG_DIR.mkdir(exist_ok=True)
    c = CONFIG["colors"]
    W, H, M = 1080, 1350, 90
    title_f, body_f, small_f = font(78, True), font(44), font(32)
    paths = []
    for i, slide in enumerate(slides, 1):
        img = Image.new("RGB", (W, H), c["background"])
        d = ImageDraw.Draw(img)
        d.rectangle([M, M, M + 120, M + 12], fill=c["accent"])
        y = M + 80
        for ln in wrap(d, slide.get("title", ""), title_f, W - 2 * M):
            d.text((M, y), ln, font=title_f, fill=c["text"])
            y += 95
        y += 40
        for ln in wrap(d, slide.get("body", ""), body_f, W - 2 * M):
            d.text((M, y), ln, font=body_f, fill=c["text"])
            y += 62
        if len(slides) > 1:
            d.text((M, H - M - 30), f"{i}/{len(slides)}", font=small_f, fill=c["accent"])
        path = IMG_DIR / f"{stem}_{i}.jpg"  # Instagram's API only accepts JPEG
        img.save(path, "JPEG", quality=95)
        paths.append(path.relative_to(ROOT).as_posix())
    return paths


# ---------------------------------------------------------------- reels (video + voiceover)

GAP = 0.35  # seconds of silence after each scene


def tts(text, out_wav):
    """Speak text into a WAV file with Piper (free, runs offline on the GitHub runner)."""
    r = CONFIG["reels"]
    subprocess.run([str(ROOT / r["piper_bin"]), "--model", str(ROOT / r["voice_model"]),
                    "--output_file", str(out_wav)],
                   input=text.encode("utf-8"), check=True, capture_output=True)


def wav_seconds(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def reel_frame(lines, scene_i, total, path):
    c = CONFIG["colors"]
    W, H, M = 1080, 1920, 90
    img = Image.new("RGB", (W, H), c["background"])
    d = ImageDraw.Draw(img)
    # progress bar across the top, one segment per scene
    seg = (W - 2 * M - (total - 1) * 12) / total
    for k in range(total):
        x0 = M + k * (seg + 12)
        d.rounded_rectangle([x0, 140, x0 + seg, 152], 6,
                            fill=c["accent"] if k <= scene_i else "#333333")
    d.text((M, 190), "CUE POINT", font=font(36, True), fill=c["accent"])
    big = font(92, True)
    block = 120 * len(lines)
    y = (H - block) // 2 - 80
    for ln in lines:
        d.text((M, y), ln, font=big, fill=c["text"])
        y += 120
    d.text((M, H - 260), f"{scene_i + 1}/{total}", font=font(40), fill=c["accent"])
    img.save(path, "PNG")


def render_reel(scenes, stem):
    build = ROOT / "build" / stem
    build.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(exist_ok=True)
    measure = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    entries, audio, params = [], b"", None
    for i, sc in enumerate(scenes):
        wav_path = build / f"s{i}.wav"
        tts(sc["voice"], wav_path)
        with wave.open(str(wav_path)) as w:
            params = params or w.getparams()
            audio += w.readframes(w.getnframes())
            audio += b"\x00" * int(GAP * w.getframerate()) * w.getsampwidth() * w.getnchannels()
        dur = wav_seconds(wav_path) + GAP
        lines = wrap(measure, sc["text"], font(92, True), 1080 - 180)[:6]
        # animate: reveal the on-screen words line by line while the voice talks
        for k in range(1, len(lines) + 1):
            frame = build / f"s{i}_{k}.png"
            reel_frame(lines[:k], i, len(scenes), frame)
            entries.append((frame, dur / len(lines)))
    voice = build / "voice.wav"
    with wave.open(str(voice), "wb") as w:
        w.setparams(params)
        w.writeframes(audio)
    lst = build / "frames.txt"
    with lst.open("w") as f:
        for frame, dur in entries:
            f.write(f"file '{frame.resolve()}'\nduration {dur:.3f}\n")
        f.write(f"file '{entries[-1][0].resolve()}'\n")
    out = IMG_DIR / f"{stem}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-i", str(voice), "-vf", "fps=30,format=yuv420p", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
                    "-shortest", "-movflags", "+faststart", str(out)], check=True)
    return out.relative_to(ROOT).as_posix()


def clean_scenes(scenes):
    out = []
    for sc in scenes[:7]:
        action = sc.get("action") if sc.get("action") in reel.ACTIONS else "overview"
        out.append({"text": str(sc.get("text", "")), "voice": str(sc.get("voice", "")),
                    "action": action, "label": str(sc.get("label", ""))[:28]})
    return [sc for sc in out if sc["voice"].strip()]


def make_carousel(slides, stem):
    """The 3D carousel; if that fails for any reason, plain text slides so the post still goes out."""
    if carousel.stills_ready():
        try:
            return [p.relative_to(ROOT).as_posix() for p in carousel.render(slides, stem, IMG_DIR)]
        except Exception as e:
            print(f"3D carousel failed, falling back to plain slides: {e}")
    plain = []
    for x in slides:
        body = x["body"] or (f"Instead of: {x['wrong']}  Do this: {x['right']}" if x["right"] else "")
        plain.append({"title": x["title"].replace("*", ""), "body": body})
    return render(plain, stem)


def make_reel(scenes, stem):
    """The 3D + animated reel; if that fails for any reason, the plain text reel so the post still goes out."""
    if reel.clips_ready():
        try:
            return reel.render(scenes, stem, IMG_DIR, CONFIG).relative_to(ROOT).as_posix()
        except Exception as e:
            print(f"3D reel failed, falling back to the plain reel: {e}")
    plain = [{**sc, "text": sc["text"].replace("*", "")} for sc in scenes]
    return render_reel(plain, stem)


def reel_due(s):
    r = CONFIG.get("reels", {})
    if not r.get("enabled"):
        return False
    if r.get("every_slot"):
        return True
    day = local_now().date().isoformat()
    return not any(p.get("format") == "reel" and str(p.get("slot", "")).startswith(day) for p in s["posts"])


# ---------------------------------------------------------------- posting times

def local_now():
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo(CONFIG.get("timezone", "America/Denver")))


def current_slot():
    """The latest posting time that has passed today, e.g. '2026-12-11#1'. None before the first one."""
    now = local_now()
    passed = [i for i, t in enumerate(CONFIG["post_times_local"])
              if now.time() >= datetime.time.fromisoformat(t)]
    return f"{now.date().isoformat()}#{passed[-1]}" if passed else None


def slot_free(s, slot):
    return not any(x.get("slot") == slot for x in s["posts"]) and slot not in s.get("skipped_slots", [])


def carousel_slot(s):
    """'2026-12-26#carousel' once the carousel time has passed on a carousel day (every N days), else None.
    Carousels are extra posts: the Reel slots stay as they are."""
    c = CONFIG.get("carousels", {})
    if not c.get("enabled"):
        return None
    now = local_now()
    start = datetime.time.fromisoformat(c.get("time_local", "15:00"))
    until = datetime.time.fromisoformat(c.get("until_local", "21:00"))   # too late tonight? wait for its next day
    if not start <= now.time() < until:
        return None
    slot = f"{now.date().isoformat()}#carousel"
    if not slot_free(s, slot):
        return None
    days = [str(p.get("slot") or p.get("date") or "")[:10] for p in s["posts"] if p.get("format") == "carousel"]
    last = max((d for d in days if len(d) == 10), default=None)
    if last and (now.date() - datetime.date.fromisoformat(last)).days < c.get("every_days", 2):
        return None
    return slot


def next_slot(s):
    """(slot, kind) of the post that's due now, or (None, None). Reel times first, then the carousel."""
    slot = current_slot()
    if slot and slot_free(s, slot):
        return slot, ("reel" if reel_due(s) else "carousel")
    slot = carousel_slot(s)
    if slot:
        return slot, "carousel"
    return None, None


def due():
    """Exit 10 if this run should post (a posting time passed with no post yet, or a retry is due)."""
    s = load_state()
    p = s.get("pending")
    if p:
        if time.time() - p.get("failed_at", 0) > 3600:
            print("Retrying a post that hasn't published yet.")
            sys.exit(10)
        print("Waiting before retrying the last failed post.")
        return
    if load_queue():
        print("A queued post is waiting.")
        sys.exit(10)
    slot, kind = next_slot(s)
    if slot:
        print(f"A {kind} is due for slot {slot}.")
        sys.exit(10)
    print("Nothing due right now.")


# ---------------------------------------------------------------- commands

def load_queue():
    """queue.json: a list of ready-written Reels ({theme, scenes, caption, hashtags, hypothesis}).
    The first one goes out at the next check instead of asking the model for a post."""
    if not QUEUE_PATH.exists():
        return []
    try:
        q = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
        return q if isinstance(q, list) else []
    except json.JSONDecodeError as e:
        print(f"queue.json isn't valid JSON, ignoring it: {e}")
        return []


def plan():
    s = load_state()
    if s.get("pending"):
        print("A post is already waiting to publish.")
        return
    queue = load_queue()
    if queue:
        update_scores(s)
        post = queue.pop(0)
        if queue:
            QUEUE_PATH.write_text(json.dumps(queue, indent=2) + "\n", encoding="utf-8")
        else:
            QUEUE_PATH.unlink()
        print(f"Using a queued post: {post.get('theme')}")
        data, kind = {"lessons": s["lessons"], "post": post}, ("carousel" if post.get("slides") else "reel")
        slot = current_slot()
        if not slot or not slot_free(s, slot):   # a queued post outside the schedule
            slot = f"{local_now().date().isoformat()}#extra{len(s['posts'])}"
    elif not alive(s):
        save_state(s)
        return
    else:
        update_scores(s)
        slot, kind = next_slot(s)
        if not slot:
            print("Nothing due right now.")
            save_state(s)
            return
        data = think(s, kind)

    def skip(why):
        # Don't come back every hour for the same slot (each try can cost money); wait for the next one.
        print(why)
        s["skipped_slots"] = (s.get("skipped_slots", []) + [slot])[-30:]
        save_state(s)

    if data is None:
        return skip(f"No post for slot {slot}.")
    s["lessons"] = data.get("lessons", s["lessons"])[:12]
    post = data["post"]
    tags = post.get("hashtags", [])
    caption = post.get("caption", "") + ("\n\n" + " ".join(tags) if tags else "")
    stem = f"{today()}_{len(s['posts'])}"
    pending = {"date": today(), "slot": slot, "theme": post.get("theme"), "caption": caption[:2200],
               "hypothesis": post.get("hypothesis")}
    if kind == "reel":
        scenes = clean_scenes(post.get("scenes") or [])
        if len(scenes) < 2:
            return skip("The answer had no usable scenes; skipping this slot.")
        pending.update(format="reel", scenes=scenes, video=make_reel(scenes, stem))
        what = f"reel, {len(scenes)} scenes: " + ", ".join(sc["action"] for sc in scenes)
    else:
        slides = carousel.clean(post.get("slides") or [], CONFIG.get("carousels", {}).get("max_slides", 8))
        if len(slides) < 3:
            return skip("The answer had too few usable slides; skipping this slot.")
        pending.update(format="carousel", concept=post.get("concept"), slides=slides,
                       images=make_carousel(slides, stem))
        what = f"carousel, {len(slides)} slides: " + ", ".join(f"{x['kind']}/{x['visual']}" for x in slides)
    s["pending"] = pending
    save_state(s)
    print(f"Planned: {post.get('theme')} ({what}). Testing: {post.get('hypothesis')}")


def publish():
    s = load_state()
    p = s.get("pending")
    if not p:
        print("Nothing to publish.")
        return
    base = CONFIG["image_base_url"].rstrip("/")
    if p.get("video"):
        # Reel: synthetic voiceover, so it's labeled as AI-generated
        container = graph_post(f"{IG_USER_ID}/media", media_type="REELS",
                               video_url=f"{base}/{p['video']}", caption=p["caption"],
                               is_ai_generated="true")["id"]
        wait_until_ready(container, tries=12, every=30)
        p["media_id"] = graph_post(f"{IG_USER_ID}/media_publish", creation_id=container)["id"]
        s["posts"].append(p)
        s["pending"] = None
        save_state(s)
        print(f"Posted reel! media id {p['media_id']}")
        return
    urls = [f"{base}/{img}" for img in p["images"]]
    if len(urls) == 1:
        container = graph_post(f"{IG_USER_ID}/media", image_url=urls[0], caption=p["caption"])["id"]
    else:
        # Instagram caps API calls per hour, so check on each item slowly instead of every few seconds.
        kids = [graph_post(f"{IG_USER_ID}/media", image_url=u, is_carousel_item="true")["id"] for u in urls]
        for k in kids:
            wait_until_ready(k, tries=12, every=10)
        container = graph_post(f"{IG_USER_ID}/media", media_type="CAROUSEL",
                               children=",".join(kids), caption=p["caption"])["id"]
    wait_until_ready(container, tries=12, every=10)
    p["media_id"] = graph_post(f"{IG_USER_ID}/media_publish", creation_id=container)["id"]
    s["posts"].append(p)
    s["pending"] = None
    save_state(s)
    print(f"Posted! media id {p['media_id']}")


def publish_safely():
    try:
        publish()
    except Exception as e:
        s = load_state()
        p = s.get("pending")
        if p:
            p["attempts"] = p.get("attempts", 0) + 1
            p["failed_at"] = time.time()
            p["error"] = str(e)[:500]
            if p["attempts"] >= 3:
                s.setdefault("failed_posts", []).append(p)
                s["pending"] = None
                print("Gave up on this post after 3 tries.")
            save_state(s)
        print(f"PUBLISH FAILED: {e}")
        sys.exit(1)


def status():
    s = load_state()
    print(f"Spent today: ${spent_today(s):.4f} / ${CONFIG['daily_budget_usd']}")
    print(f"Spent this month: ${spent_month(s):.4f} / ${CONFIG['monthly_budget_usd']}")
    print("Alive" if spent_month(s) < CONFIG["monthly_budget_usd"] else "DEAD until next month")
    if s["followers"]:
        last = sorted(s["followers"])[-1]
        print(f"Followers: {s['followers'][last]} ({last})")
    print(f"Posts: {len(s['posts'])}")
    print("Lessons:\n" + "\n".join(f"  - {l}" for l in s["lessons"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"due": due, "plan": plan, "publish": publish_safely, "status": status}.get(cmd, status)()
