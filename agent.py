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

ROOT = pathlib.Path(__file__).parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_PATH = ROOT / "state.json"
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

    cutoff = datetime.date.today() - datetime.timedelta(days=14)
    for p in s["posts"]:
        if not p.get("media_id") or datetime.date.fromisoformat(p["date"]) < cutoff:
            continue  # older posts are final, stop re-checking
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


REEL_FORMAT = """TODAY'S POST MUST BE A REEL: a short animated instruction video with a voiceover.
- 4-7 scenes. Each scene: "text" = big on-screen words (max ~10 words), "voice" = what the narrator says
  over it (1-2 natural, spoken sentences, max ~25 words). Total voiceover ~60-80 words (20-30 seconds).
- Scene 1 is the hook: say the payoff in the first 2 seconds. Last scene: a quick recap or one clear next step.
- Write the voice like a real DJ talking to a friend: contractions, short sentences, no reading of hashtags or symbols.
Return ONLY a JSON object, no other text:
{"lessons": ["..."],
  "post": {"theme": "...", "format": "reel",
           "scenes": [{"text": "...", "voice": "..."}],
           "caption": "...", "hashtags": ["#..."],
           "hypothesis": "what this post tests"}}"""


def think(s, want_reel=False):
    import anthropic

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
  Only keep lessons the scores support; drop ones the data contradicts.
- About 70% of the time, build on what's working. About 30% of the time, test something new. Say what you're testing.
- Posts are text-on-image graphics: either "single" (1 slide) or "carousel" (2-{CONFIG['max_slides']} slides).
  Slide titles: max ~8 words. Slide body: max ~30 words. The first slide's title is the hook.
- Never invent fake stats, quotes or claims. No engagement bait like "comment YES".

Return ONLY a JSON object, no other text:
{{"lessons": ["..."],
  "post": {{"theme": "...", "format": "single" or "carousel",
           "slides": [{{"title": "...", "body": "..."}}],
           "caption": "...", "hashtags": ["#..."],
           "hypothesis": "what this post tests"}}}}"""
    if want_reel:
        system = system[: system.index("Return ONLY a JSON object")] + REEL_FORMAT

    user = f"Today is {today()}.\n\nYOUR CURRENT LESSONS:\n" + \
           ("\n".join(f"- {l}" for l in s["lessons"]) or "(none yet)") + \
           f"\n\n{scoreboard(s)}\n\nUpdate your lessons, then design today's post."

    # Hard spending limit: refuse to make a call that could push past today's budget.
    max_out = CONFIG["max_output_tokens"]
    worst_case = cost_of((len(system) + len(user)) / 3, max_out)
    if spent_today(s) + worst_case > CONFIG["daily_budget_usd"] or \
       spent_month(s) + worst_case > CONFIG["monthly_budget_usd"]:
        print(f"Skipping: this call could cost up to ${worst_case:.3f}, which would go over budget.")
        return None

    resp = anthropic.Anthropic().messages.create(
        model=CONFIG["model"], max_tokens=max_out, system=system,
        messages=[{"role": "user", "content": user}],
    )
    cost = cost_of(resp.usage.input_tokens, resp.usage.output_tokens)
    s["spend"][today()] = round(spent_today(s) + cost, 6)
    print(f"Thinking cost ${cost:.4f}. Spent today ${spent_today(s):.4f}, this month ${spent_month(s):.4f}")

    text = "".join(b.text for b in resp.content if b.type == "text")
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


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


def reel_due(s):
    r = CONFIG.get("reels", {})
    if not r.get("enabled"):
        return False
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
    slot = current_slot()
    if slot and not any(x.get("slot") == slot for x in s["posts"]):
        print(f"Post due for slot {slot}.")
        sys.exit(10)
    print("Nothing due right now.")


# ---------------------------------------------------------------- commands

def plan():
    s = load_state()
    if s.get("pending"):
        print("A post is already waiting to publish.")
        return
    if not alive(s):
        save_state(s)
        return
    update_scores(s)
    want_reel = reel_due(s)
    data = think(s, want_reel)
    if data is None:
        save_state(s)
        return
    s["lessons"] = data.get("lessons", s["lessons"])[:12]
    post = data["post"]
    tags = post.get("hashtags", [])
    caption = post.get("caption", "") + ("\n\n" + " ".join(tags) if tags else "")
    stem = f"{today()}_{len(s['posts'])}"
    pending = {"date": today(), "slot": current_slot(), "theme": post.get("theme"), "caption": caption[:2200],
               "hypothesis": post.get("hypothesis")}
    if want_reel and post.get("scenes"):
        scenes = post["scenes"][:7]
        pending.update(format="reel", scenes=scenes, video=render_reel(scenes, stem))
        what = f"reel, {len(scenes)} scenes"
    else:
        slides = post["slides"][: CONFIG["max_slides"]]
        pending.update(format=post.get("format"), slides=slides, images=render(slides, stem))
        what = f"{len(slides)} slide(s)"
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
        kids = [graph_post(f"{IG_USER_ID}/media", image_url=u, is_carousel_item="true")["id"] for u in urls]
        for k in kids:
            wait_until_ready(k)
        container = graph_post(f"{IG_USER_ID}/media", media_type="CAROUSEL",
                               children=",".join(kids), caption=p["caption"])["id"]
    wait_until_ready(container)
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
