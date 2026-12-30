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
# Newer features (trial Reels, Reel watch time and skip rate) use a newer API version; everything else stays put.
GRAPH_NEW = f"https://graph.facebook.com/{CONFIG.get('graph_api_version_new', 'v27.0')}"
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

def graph_get(path, base=GRAPH, **params):
    params["access_token"] = IG_TOKEN
    data = requests.get(f"{base}/{path}", params=params, timeout=30).json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", data["error"]))
    return data


def graph_post(path, base=GRAPH, **params):
    params["access_token"] = IG_TOKEN
    data = requests.post(f"{base}/{path}", data=params, timeout=60).json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", data["error"]))
    return data


def wait_until_ready(container_id, tries=30, every=5):
    for _ in range(tries):
        status = graph_get(container_id, fields="status_code").get("status_code")
        if status in ("FINISHED", "PUBLISHED"):
            return
        if status == "ERROR":
            raise RuntimeError(f"Instagram couldn't process container {container_id}")
        time.sleep(every)
    raise RuntimeError(f"Container {container_id} never finished processing")


def reward(m):
    """The agent's reward: weighted engagement plus followers won. Tune weights in config.json."""
    w = CONFIG["reward_weights"]
    return round(sum(m.get(k, 0) * w.get(k, 0) for k in w), 2)


REEL_METRICS = "reach,saved,shares,views,ig_reels_avg_watch_time,reels_skip_rate"
FEED_METRICS = "reach,saved,shares,follows,profile_visits"
BASIC_METRICS = "reach,saved,shares"


def fetch_insights(p):
    """Rich metrics on the newer API version, falling back to the basic three if Instagram refuses them."""
    rich = REEL_METRICS if p.get("format") == "reel" else FEED_METRICS
    out = {}
    for base, metric in ((GRAPH_NEW, rich), (GRAPH, BASIC_METRICS)):
        try:
            for item in graph_get(f"{p['media_id']}/insights", base=base, metric=metric).get("data", []):
                v = item["values"][0]["value"] if item.get("values") else item.get("total_value", {}).get("value")
                if isinstance(v, (int, float)):
                    out[item["name"]] = v
            return out
        except Exception as e:
            print(f"Insights ({metric}) unavailable for {p['media_id']}: {e}")
    return out


def posted_time(p):
    """When a post went out (seconds). Older posts only have the date they were planned."""
    if p.get("posted_ts"):
        return p["posted_ts"]
    return datetime.datetime.fromisoformat(p["date"] + "T18:00:00+00:00").timestamp()


def bootstrap_follows(s):
    """First run with the follow tracker: split each day's follower gain across the posts that went out
    the day before or that day, by reach. A rough start; live tracking takes over from here."""
    days = sorted(s.get("followers", {}))
    for prev, day in zip(days, days[1:]):
        gain = s["followers"][day] - s["followers"][prev]
        if gain <= 0:
            continue
        window = [p for p in s["posts"] if prev <= p.get("date", "") <= day and p.get("metrics")]
        total = sum(p["metrics"].get("reach", 0) for p in window)
        for p in window:
            if total:
                p["follows_est"] = round(p.get("follows_est", 0) + gain * p["metrics"].get("reach", 0) / total, 2)


def update_scores(s):
    now = time.time()
    followers = None
    try:
        followers = graph_get(IG_USER_ID, fields="followers_count")["followers_count"]
        s["followers"][today()] = followers
    except Exception as e:
        print("Couldn't read followers:", e)
    if "follower_log" not in s:
        bootstrap_follows(s)
        s["follower_log"] = []

    # Instagram limits how many API calls the app can make per hour. New posts (under 3 days) are where the
    # learning is, so re-check them every 3 hours; older ones every 20 hours, and stop at 10 days.
    cutoff = datetime.date.today() - datetime.timedelta(days=10)
    gains = {}
    for p in s["posts"]:
        if not p.get("media_id") or datetime.date.fromisoformat(p["date"]) < cutoff:
            continue
        young = now - posted_time(p) < 3 * 86400
        if now - p.get("scored_at", 0) < (3 if young else 20) * 3600:
            continue
        try:
            m = graph_get(p["media_id"], fields="like_count,comments_count,permalink")
            metrics = {"likes": m.get("like_count", 0), "comments": m.get("comments_count", 0)}
            metrics.update(fetch_insights(p))
            old = (p.get("metrics") or {}).get("reach", 0)
            gains[p["media_id"]] = max(0, metrics.get("reach", 0) - old)
            p["metrics"] = metrics
            p["permalink"] = m.get("permalink")
            p["scored_at"] = now
        except Exception as e:
            print(f"Couldn't score {p['media_id']}: {e}")

    # Instagram doesn't say which Reel won a follower, so share each new follower between the posts that
    # gained reach since the last check, in proportion to the reach they gained.
    log = s["follower_log"]
    if followers is not None:
        if log and gains:
            delta = followers - log[-1][1]
            total = sum(gains.values())
            if delta and total:
                for p in s["posts"]:
                    g = gains.get(p.get("media_id"), 0)
                    if g:
                        p["follows_est"] = round(max(0, p.get("follows_est", 0) + delta * g / total), 2)
        if not log or gains:      # only move the baseline when the gain was shared out
            log.append([round(now), followers])
        s["follower_log"] = log[-500:]

    for p in s["posts"]:
        if p.get("metrics"):
            p["score"] = reward({**p["metrics"], "follows_est": p.get("follows_est", 0)})


# ---------------------------------------------------------------- the brain

def hook_of(p):
    first = (p.get("slides") or p.get("scenes") or [{}])[0]
    return (first.get("title") or first.get("text") or "").replace("*", "")


def post_line(p):
    m = p.get("metrics") or {}
    reach = m.get("reach", 0)
    bits = [f"reach {reach}", f"saves {m.get('saved', 0)}", f"shares {m.get('shares', 0)}",
            f"likes {m.get('likes', 0)}", f"comments {m.get('comments', 0)}"]
    if p.get("follows_est") is not None:
        rate = 1000 * p["follows_est"] / reach if reach else 0
        bits.append(f"follows ~{p['follows_est']:.1f} ({rate:.1f} per 1k reach)")
    if m.get("ig_reels_avg_watch_time"):
        bits.append(f"avg watch {m['ig_reels_avg_watch_time'] / 1000:.1f}s")
    if m.get("reels_skip_rate") is not None:
        bits.append(f"skip rate {m['reels_skip_rate']}%")
    kind = p.get("format") or "?"
    if p.get("trial"):
        kind += " (TRIAL: non-followers only)"
    extra = f" | concept: {p['concept']}" if p.get("concept") else ""
    if p.get("series"):
        extra += f" | series: {p['series']}"
    if p.get("share_line"):
        extra += f" | share line: {p['share_line']!r}"
    if p.get("experiment"):
        extra += f" | test block: {p['experiment']}"
    return (f"- {p['date']} | {kind} | hook: {hook_of(p)!r}{extra} | SCORE {p.get('score')} | "
            + ", ".join(bits) + f" | theme: {p.get('theme')} | was testing: {str(p.get('hypothesis'))[:220]}")


def follower_story(s):
    days = sorted(s.get("followers", {}))
    if not days:
        return ""
    rows = []
    for prev, day in zip(days, days[1:]):
        if day < days[-1] and len(days) > 8 and day < days[-8]:
            continue
        posted = [p for p in s["posts"] if p.get("date") == day]
        rows.append(f"  {day}: {s['followers'][day]} followers ({s['followers'][day] - s['followers'][prev]:+d}); "
                    f"posts planned that day: {len(posted)}, their reach so far: "
                    f"{sum((p.get('metrics') or {}).get('reach', 0) for p in posted)}")
    reach = sum((p.get("metrics") or {}).get("reach", 0) for p in s["posts"][-15:])
    won = sum(p.get("follows_est", 0) for p in s["posts"][-15:])
    rate = f"{1000 * won / reach:.1f}" if reach else "?"
    g = CONFIG.get("goal", {})
    goal = ""
    if g:
        left = g["followers"] - s["followers"][days[-1]]
        by = f"by {g['by']}" if g["by"] >= today() else f"(the {g['by']} deadline has passed; keep going)"
        goal = (f"\nGOAL: {g['followers']} followers {by}. Now {s['followers'][days[-1]]}, so {left} to go. "
                f"Over the last 15 posts, about {rate} follows per 1,000 reach.")
    return "FOLLOWERS BY DAY (UTC):\n" + "\n".join(rows) + goal


def scoreboard(s):
    now = time.time()
    scored = [p for p in s["posts"] if "score" in p and now - posted_time(p) >= 20 * 3600]
    scored.sort(key=lambda p: p["score"], reverse=True)
    growing = [p for p in s["posts"] if "score" in p and now - posted_time(p) < 20 * 3600]
    parts = []
    if scored:
        parts.append("BEST POSTS:\n" + "\n".join(post_line(p) for p in scored[:8]))
        parts.append("WORST POSTS:\n" + "\n".join(post_line(p) for p in scored[-5:]))
    else:
        parts.append("No scored posts yet. You are just starting: explore different formats and themes.")
    if growing:
        parts.append("STILL GROWING (under 20 hours old, numbers will rise):\n" +
                     "\n".join(post_line(p) for p in growing))
    recent = s["posts"][-12:]
    if recent:
        parts.append("LAST 12 POSTS (don't repeat these):\n" +
                     "\n".join(f"- {p['date']}: {p.get('theme')}" for p in recent))
    story = follower_story(s)
    if story:
        parts.append(story)
    return "\n\n".join(parts)


REEL_CONCEPTS = [
    "Hear the difference: a fix list (or one mistake) where viewers HEAR it: the wrong mix plays, then the right "
    "one (demo field). New format: nobody else's tips let you hear the mistake, so test it against the fix list",
    "Fix list: 3 habits or mistakes and the fix for each (the best post so far: 3 amateur habits, 1,357 reach)",
    "Rescue trick: a panic moment mid-set and the one move that saves it (panic loop: 998 reach)",
    "Stop doing this: the common move, why it sounds bad, the better move",
    "Beginner vs pro: the same moment played two ways, one scene each, then the difference",
    "Myth vs truth: something beginners believe and what actually works",
    "Guess what's wrong: describe a mix going bad, make them guess, then reveal the cause and the fix",
    "Learn it in 20 seconds: one move with exact counts and knob positions, fast",
    "One control, three uses: everything one knob or button can do",
    "POV: your first gig and something goes wrong, and what you do in the next 8 bars",
    "Series episode: part of a named series (like 'Fix my mix', 'Day N of learning to DJ'), ending on what's next",
    "3-second save quiz: a live emergency with A/B/C answers on the first frame (quiz action), a 3-2-1 countdown, "
    "the reveal, then why the wrong answers fail. Gives viewers a real reason to comment their pick",
]


def reel_format(trial=False):
    visuals = "\n".join(f"    {k}: {v}" for k, v in reel.ACTIONS.items())
    concepts = "\n".join(f"  - {c}" for c in REEL_CONCEPTS)
    demos = "\n".join(f"    {k}: {v['kind']}, {v['sound']}" for k, v in reel.DEMOS.items()) or "    (none installed)"
    if trial:
        slot = """THIS SLOT IS A TRIAL REEL. Instagram shows it ONLY to non-followers, and it stays off the profile grid
unless it performs well (then it graduates to the profile by itself). So it's the place for bold experiments:
a concept, hook style, pace or topic you haven't tried yet, or a sharp twist on a winner. Be braver here than in
a main Reel, but keep it useful and true. Say exactly what you're testing in the hypothesis."""
    else:
        slot = """THIS SLOT IS A MAIN REEL: it goes to followers and strangers and stays on the profile grid, where people decide
whether to follow. Lean on what's proven to win reach AND follows (about 70%), with one deliberate change to test."""
    return f"""THE FORMAT: every post is a Reel, a 20-40 second animated lesson with a voiceover and a light house beat
(ear demos make it longer, which is fine: across millions of Reels, 30-60 seconds gets the most views, as long as
people keep watching).
Each scene plays over a 3D animation of the Cue Point controller (or a 2D diagram) that you pick with "action":
{visuals}
- 4-7 scenes. "text" = big on-screen words, max ~10. Wrap the 1-2 words that matter in *asterisks* to
  highlight them in yellow. "voice" = what the narrator says over it: 1-2 spoken sentences, max ~25 words.
  Total voiceover ~60-80 words. "label" = up to 3 words naming the control in the shot (like "LOW EQ"),
  or "" when there's nothing to point at. Pick the action that shows what the voice is talking about.
- "options" and "answer" are only for the quiz action; every other scene gets [] and -1. A quiz reel: scene 1
  asks the question with 3 "options" (max 5 words each, the right one not always C), scene 2 is the countdown
  (same options, voice just "Three. Two. One."), scene 3 is the reveal (same options, "answer" = the right
  one's index: 0, 1 or 2), then a scene on why the wrong ones fail and the rule. Say letters on screen only:
  the voice reads a lone "A" badly, so name the move instead ("The jog nudge only fixes...").
- "demo" plays a real ear demo right AFTER the scene's line: the beat drops out, the demo plays alone for
  about 4 seconds, and a big red WRONG or yellow RIGHT badge and a level meter show while it plays. The hook
  frame gets a SOUND ON tag. Available demos (name: wrong/right, what you hear):
{demos}
  Use them in pairs: the wrong one, then its fix ("Here's both basslines at full." then "Now swap them on
  the one."). 2-4 demos per Reel, never on the last scene, and "" on every other scene. Each one adds ~4
  seconds, so keep those lines short (max ~14 words) and the Reel to 4-6 scenes. The on-screen text says what
  to listen for, since the voice is silent while it plays. A wrong demo on scene 1 makes a strong hook: the
  ugly sound in the first 3 seconds, the fix right after. Only use a demo that really is what the scene says.
- Scene 1 is the hook and the thumbnail: say the payoff in the first 2 seconds. The last scene is the one-line
  rule, shown on a yellow card.
- Write the voice like a real DJ talking to a friend: contractions, short sentences, nothing to read aloud
  that's a symbol or hashtag. Many people watch muted, so the on-screen text must make sense alone.
- CAPTION = search. Instagram search matches the words people type against captions, so open the caption with
  a plain line using those words ("How to beatmatch by ear on a DDJ-FLX4", "DJ transition tips for
  beginners"), then the fix list or steps. Max 5 hashtags (Instagram's limit), specific ones like #djtips
  #beginnerdj #djtransitions. Never ask for a single word or emoji in the comments: Instagram limits reach for
  that. An honest question is fine ("Which one did you do this week?").

{slot}

CONCEPTS (pick one, or invent a better one, and name it in "concept"; vary them and learn which win):
{concepts}

FOLLOWS: the end card shows "FOLLOW @cuepoint.daily" with your "follow_line" under it: max 6 words giving a
real reason to follow, like "A new fix every day" or "Part 2 tomorrow: the bass swap". The last scene's voice can
end with a short spoken version of it. A "series" post promises what the next part covers; set "series" to
"Series name, part N" (or "" if it isn't one). Only promise a next part you'll actually make: open series are
listed for you and get finished in the next main Reels.
SENDS: under the follow card, a yellow chip shows your "share_line": max ~7 words (about 40 characters), the
specific friend this Reel is for, like "Send this to the DJ who slams the fader" or "Send this to your NYE b2b
partner". A DM send is the strongest signal Instagram uses to show a Reel to strangers, so make it a person
viewers instantly picture.
Return ONLY a JSON object, no other text:
{{"lessons": ["..."],
  "post": {{"theme": "...", "concept": "...", "series": "...", "follow_line": "...", "share_line": "...",
           "scenes": [{{"text": "...", "voice": "...", "action": "...", "label": "...", "demo": "", "options": [], "answer": -1}}],
           "caption": "...", "hashtags": ["#..."], "hypothesis": "what this post tests"}}}}"""


def reel_schema():
    scene = {"type": "object", "additionalProperties": False,
             "required": ["text", "voice", "action", "label", "demo", "options", "answer"],
             "properties": {"text": {"type": "string"}, "voice": {"type": "string"},
                            "action": {"type": "string", "enum": list(reel.ACTIONS)},
                            "label": {"type": "string"},
                            "demo": {"type": "string", "enum": ["", *reel.DEMOS]},
                            "options": {"type": "array", "items": {"type": "string"}},
                            "answer": {"type": "integer"}}}
    text = {"type": "string"}
    post = {"type": "object", "additionalProperties": False,
            "required": ["theme", "concept", "series", "follow_line", "share_line", "scenes", "caption", "hashtags",
                         "hypothesis"],
            "properties": {"theme": text, "concept": text, "series": text, "follow_line": text, "share_line": text,
                           "scenes": {"type": "array", "items": scene},
                           "caption": text, "hashtags": {"type": "array", "items": text}, "hypothesis": text}}
    return {"type": "object", "additionalProperties": False, "required": ["lessons", "post"],
            "properties": {"lessons": {"type": "array", "items": text}, "post": post}}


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


def call_claude(system, user, schema, effort=None, max_tokens=None):
    """One request to the model in config.json, with server-side refusal fallbacks when they're turned on."""
    import anthropic

    client = anthropic.Anthropic()
    params = {"model": CONFIG["model"], "max_tokens": max_tokens or CONFIG["max_output_tokens"], "system": system,
              "messages": [{"role": "user", "content": user}]}
    oc = {}
    if effort or CONFIG.get("effort"):
        oc["effort"] = effort or CONFIG["effort"]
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


def open_series(s):
    """Series whose latest part went out in the last 4 days, with what was promised next."""
    latest = {}
    for p in s["posts"]:
        name = (p.get("series") or "").rsplit(",", 1)[0].strip()
        if name:
            latest[name] = p
    cutoff = (datetime.date.today() - datetime.timedelta(days=4)).isoformat()
    return [f"{p['series']} went out {p['date']}; it promised: {p.get('follow_line') or 'a next part'}"
            for p in latest.values() if p["date"] >= cutoff]


# ---------------------------------------------------------------- the 30-day growth test

def experiment_blocks():
    """[(method, first_day, last_day)] from config.json's experiments: one method per block, local dates."""
    x = CONFIG.get("experiments") or {}
    if not x.get("methods") or not x.get("start"):
        return []
    start, n = datetime.date.fromisoformat(x["start"]), int(x.get("days_each", 3))
    return [(m, start + datetime.timedelta(days=n * i), start + datetime.timedelta(days=n * i + n - 1))
            for i, m in enumerate(x["methods"])]


def current_experiment(day=None):
    """The method being tested today, or None before or after the test."""
    day = day or local_now().date()
    return next((m for m, a, b in experiment_blocks() if a <= day <= b), None)


def test_over(day=None):
    blocks = experiment_blocks()
    return bool(blocks) and (day or local_now().date()) > blocks[-1][2]


def block_stats(posts, days):
    """Numbers for one block's Reels. follows/day is the headline: it counts volume as well as quality."""
    reach = sum((p.get("metrics") or {}).get("reach", 0) for p in posts)
    follows = sum(p.get("follows_est") or 0 for p in posts)
    shares = sum((p.get("metrics") or {}).get("shares", 0) for p in posts)
    saves = sum((p.get("metrics") or {}).get("saved", 0) for p in posts)
    skips = [p["metrics"]["reels_skip_rate"] for p in posts if (p.get("metrics") or {}).get("reels_skip_rate")]
    scores = [p["score"] for p in posts if p.get("score") is not None]
    return {"posts": len(posts), "reach": reach, "follows": round(follows, 1),
            "follows_per_day": round(follows / max(1, days), 2),
            "follows_per_1k": round(1000 * follows / reach, 1) if reach else 0,
            "saves_per_1k": round(1000 * saves / reach, 1) if reach else 0,
            "sends_per_1k": round(1000 * shares / reach, 1) if reach else 0,
            "skip": round(sum(skips) / len(skips), 1) if skips else None,
            "score": round(sum(scores) / len(scores), 1) if scores else 0}


def experiment_results(s, day=None):
    """[(method, first, last, status, stats)] for every block, plus the baseline before the test."""
    day = day or local_now().date()
    out = []
    for m, a, b in experiment_blocks():
        status = "done" if day > b else ("RUNNING NOW" if a <= day else "upcoming")
        posts = [p for p in s["posts"] if p.get("experiment") == m["id"] and p.get("format") == "reel"]
        out.append((m, a, b, status, block_stats(posts, (min(day, b) - a).days + 1)))
    return out


def experiment_winner(s, day=None):
    """The finished block with the most follows per day (then the best score per post); None if there's none."""
    done = [(m, st) for m, a, b, status, st in experiment_results(s, day) if status == "done" and st["posts"] >= 3]
    if not done:
        return None
    return max(done, key=lambda x: (x[1]["follows_per_day"], x[1]["score"]))[0]


def baseline_stats(s):
    x = CONFIG.get("experiments") or {}
    blocks = experiment_blocks()
    if not blocks or not x.get("baseline_from"):
        return None
    a = datetime.date.fromisoformat(x["baseline_from"])
    end = blocks[0][1]
    posts = [p for p in s["posts"] if p.get("format") == "reel" and not p.get("experiment")
             and a.isoformat() <= p.get("date", "") < end.isoformat()]
    return a, end - datetime.timedelta(days=1), block_stats(posts, (end - a).days)


def stats_line(st):
    skip = f"{st['skip']}%" if st["skip"] is not None else "?"
    return (f"{st['posts']} Reels, {st['reach']} reach, ~{st['follows']} follows = {st['follows_per_day']}/day "
            f"({st['follows_per_1k']} per 1k reach), saves {st['saves_per_1k']}/1k, sends {st['sends_per_1k']}/1k, "
            f"skip {skip}, score {st['score']}/post")


def experiment_report(s, day=None):
    rows = experiment_results(s, day)
    if not rows:
        return ""
    lines = ["30-DAY GROWTH TEST: one method per 3-day block; the winner (most follows per day, then score per "
             "post) becomes the default after the last block. Posts keep gaining for a few days, so a block that "
             "just ended can still rise."]
    base = baseline_stats(s)
    if base:
        lines.append(f"  Baseline before the test ({base[0]:%b %d}-{base[1]:%b %d}): {stats_line(base[2])}")
    for k, (m, a, b, status, st) in enumerate(rows, 1):
        lines.append(f"  {k}. {m['name']} ({a:%b %d}-{b:%b %d}) {status}"
                     + (f": {stats_line(st)}" if status != "upcoming" else ""))
    return "\n".join(lines)


def schedule_method(s=None):
    """The method whose schedule and budget apply now: today's block, or the winner once the test is over."""
    m = current_experiment()
    if m is None and s is not None and test_over():
        m = experiment_winner(s)
    return m or {}


def post_times(s=None):
    return schedule_method(s).get("post_times_local") or CONFIG["post_times_local"]


def daily_budget(s=None):
    return schedule_method(s).get("daily_budget_usd") or CONFIG["daily_budget_usd"]


def experiment_prompt(s):
    """What the model is told about the test: this block's method, or the winner to stick with."""
    m = current_experiment()
    report = experiment_report(s)
    if m:
        k = [x[0]["id"] for x in experiment_blocks()].index(m["id"]) + 1
        a, b = next((a, b) for x, a, b in experiment_blocks() if x["id"] == m["id"])
        return (f"THIS BLOCK'S EXPERIMENT ({k} of {len(experiment_blocks())}, {a:%b %d}-{b:%b %d}): "
                f"{m['name']}. {m['brief']}\nEvery Reel in this block applies it, trial Reels included: it "
                "replaces the 70/30 rule for now. Keep everything else on what's proven (payoff-first hooks, "
                "named controls, the rule card, the share line), so the method is the one thing that changes, "
                f"and name it in your hypothesis.\n{report}\n\n")
    if test_over():
        w = experiment_winner(s)
        if w:
            ranked = sorted((x for x in experiment_results(s) if x[3] == "done" and x[4]["posts"] >= 3),
                            key=lambda x: (x[4]["follows_per_day"], x[4]["score"]), reverse=True)
            runner = ranked[1][0] if len(ranked) > 1 else None
            return (f"THE 30-DAY TEST IS OVER. The winner is {w['name']}: {w['brief']}\nMake it your default "
                    "(about 70% of Reels)" + (f"; spend the other 30% on the runner-up, {runner['name']}: "
                                              f"{runner['brief']}" if runner else "") +
                    f"\n{report}\n\n")
    return ""


def moments_now():
    """Timely angles from config.json whose dates include today, for the prompt."""
    day = local_now().date().isoformat()
    m = current_experiment()
    if m and m["id"] != "timely":
        return ""           # during the test, only the timely block uses these
    live = [m["angle"] for m in CONFIG.get("moments", []) if m.get("from", "") <= day <= m.get("to", "")]
    if not live:
        return ""
    return ("TIMELY RIGHT NOW (timely, useful posts get searched and sent; use one of these for about one "
            "main Reel a day when it fits, still in your best-performing formats, never forced):\n" +
            "\n".join(f"- {a}" for a in live) + "\n\n")


def think(s, kind="reel", trial=False):
    a = CONFIG["account"]
    system = f"""You are an autonomous agent that fully runs one Instagram account and is trying to grow it.
The goal is FOLLOWERS. Followers come from strangers who see a Reel, like it enough to check the profile,
and follow because they want more. So two things matter: reach (a hook that stops the scroll, a video people
watch to the end, save and send to a friend) and conversion (a clear reason to follow: a series, a promise of
more, an account that's obviously the place for this).
Your reward per post: score = {json.dumps(CONFIG['reward_weights'])} (metric x weight, summed).
"follows_est" is your share of the new followers, estimated from the reach each post gained while they arrived.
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
- Never invent fake stats, quotes or claims. No engagement bait like "comment YES" (an honest reason to follow is fine).

{reel_format(trial) if kind == "reel" else carousel_format()}"""

    user = f"Today is {today()}.\n\n{experiment_prompt(s)}{moments_now()}YOUR CURRENT LESSONS:\n" + \
           ("\n".join(f"- {l}" for l in s["lessons"]) or "(none yet)") + \
           f"\n\n{scoreboard(s)}\n\n{recent_comments(s)}"
    if kind == "reel":
        user += ("Note: every Reel now has 3D controller animation, so lessons about the old plain formats "
                 "are history. Reels before 2026-12-25 were plain text on black. Follow estimates start "
                 "2026-12-27 (earlier ones are a rough split of each day's gain).\n")
        recent = [p["concept"] for p in s["posts"] if p.get("format") == "reel" and p.get("concept")][-6:]
        user += f"Recent Reel concepts: {'; '.join(recent) or 'none recorded yet'}\n"
        series = open_series(s)
        if series and not trial:
            user += "OPEN SERIES (deliver the next part soon, in a main Reel):\n" + \
                    "\n".join(f"- {x}" for x in series) + "\n"
        user += "\n"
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
        if spent_today(s) + worst_case > daily_budget(s) or \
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


# ---------------------------------------------------------------- replies to comments on our own Reels

PERMISSION_HINTS = ("permission", "(#10)", "(#200)", "(#3)", "not authorized", "requires")


def replies_paused(s):
    return time.time() < s.get("replies_paused_until", 0)


def unanswered_comments(s):
    """Top-level comments on the account's recent posts that it hasn't answered or decided to skip."""
    c = CONFIG.get("replies", {})
    me = c.get("handle", "cuepoint.daily")
    done = set(s.get("replied_comments", []))
    cutoff = time.time() - c.get("days_back", 14) * 86400
    out = []
    for p in reversed(s["posts"]):
        if not p.get("media_id") or posted_time(p) < cutoff or not (p.get("metrics") or {}).get("comments"):
            continue
        data = graph_get(f"{p['media_id']}/comments", fields="id,text,username,timestamp,replies{username}",
                         limit=50)
        for cm in data.get("data", []):
            if cm["id"] in done or cm.get("username") == me:
                continue
            if any(r.get("username") == me for r in (cm.get("replies") or {}).get("data", [])):
                continue        # already answered, by hand or on an earlier run
            out.append({"id": cm["id"], "text": cm.get("text", ""), "post": p})
    return out


def reply_rules():
    a = CONFIG["account"]
    return f"""You are @cuepoint.daily replying to comments on your own Instagram Reels.
Voice: {a['voice']}
Never: {a['never']}

For each comment, write a reply that answers what that person actually said:
- A question: answer it with one concrete tip (the control, the count, the knob position).
- Their own mistake or story: relate to it in a few words, then one line that helps.
- An answer to the Reel's question: react to their specific answer.
- Praise or just an emoji: a short, warm thanks, sometimes with a tiny tip or a question back.
Sometimes end with a short question back when it fits naturally, so the conversation keeps going; not every time.
Max ~25 words, 1-2 sentences, at most one emoji. No hashtags, no links, no asking them to follow, DM, share or
comment, no promises of future posts, no made-up stats or claims about gigs you've played. Never argue.
If someone asks whether this account is AI: be honest that the Reels are made with AI tools.
Reply in the commenter's language.
Return an empty reply ("") to skip a comment that is spam, a bot, self-promotion, hostile, sexual, about
politics, or anything else a friendly DJ-tips account shouldn't engage with.
Return ONLY JSON: {{"replies": [{{"id": "...", "reply": "..."}}]}}, one entry per comment, same ids."""


def write_replies(s, comments):
    """{comment_id: reply text ('' = skip)} from one small model call, inside the daily budget."""
    user = "Comments to answer:\n" + "\n".join(
        f"- id {c['id']} | on the Reel {hook_of(c['post'])!r} (theme: {str(c['post'].get('theme'))[:160]}) | "
        f"comment: {c['text'][:400]!r}" for c in comments)
    worst = cost_of((len(reply_rules()) + len(user)) / 3, 2000)
    if spent_today(s) + worst > daily_budget(s) or spent_month(s) + worst > CONFIG["monthly_budget_usd"]:
        print("Skipping replies: over budget for today.")
        return {}
    schema = {"type": "object", "additionalProperties": False, "required": ["replies"],
              "properties": {"replies": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["id", "reply"],
                  "properties": {"id": {"type": "string"}, "reply": {"type": "string"}}}}}}
    resp = call_claude(reply_rules(), user, schema, effort="low", max_tokens=2000)
    s["spend"][today()] = round(spent_today(s) + usage_cost(resp), 6)
    save_state(s)
    if resp.stop_reason != "end_turn":
        print(f"No usable replies (stop reason: {resp.stop_reason}).")
        return {}
    text = next((b.text for b in reversed(resp.content) if b.type == "text"), "")
    try:
        items = json.loads(text[text.find("{"): text.rfind("}") + 1]).get("replies", [])
    except json.JSONDecodeError:
        return {}
    wanted = {c["id"] for c in comments}
    return {str(r.get("id")): str(r.get("reply") or "").strip() for r in items if str(r.get("id")) in wanted}


def answer_comments(s):
    """Reply to new comments on recent posts (at most max_per_run a run, at most every 30 minutes).
    Needs the comments permission on the token; without it, try again in 12 hours."""
    c = CONFIG.get("replies", {})
    if not c.get("enabled") or replies_paused(s) or time.time() - s.get("replies_checked_at", 0) < 1800:
        return
    s["replies_checked_at"] = time.time()
    try:
        todo = unanswered_comments(s)[: c.get("max_per_run", 10)]
    except RuntimeError as e:
        if any(h in str(e).lower() for h in PERMISSION_HINTS):
            s["replies_paused_until"] = time.time() + 12 * 3600
            s["replies_error"] = str(e)[:300]
            print(f"Comment replies need the comments permission on the token; trying again in 12 hours. ({e})")
        else:
            print(f"Couldn't read comments: {e}")
        save_state(s)
        return
    if not todo:
        save_state(s)
        return
    replies = write_replies(s, todo)
    log, done = s.get("comment_log", []), s.get("replied_comments", [])
    for cm in todo:
        if cm["id"] not in replies:
            continue                     # the model left it out; ask again next time
        text = replies[cm["id"]][:300]
        try:
            if text:
                graph_post(f"{cm['id']}/replies", message=text)
        except RuntimeError as e:
            if any(h in str(e).lower() for h in PERMISSION_HINTS):
                s["replies_paused_until"] = time.time() + 12 * 3600
                s["replies_error"] = str(e)[:300]
                print(f"Replying needs the comments permission; trying again in 12 hours. ({e})")
                break
            print(f"Couldn't reply to {cm['id']}: {e}")
            continue
        done.append(cm["id"])
        log.append({"ts": round(time.time()), "media_id": cm["post"]["media_id"], "comment": cm["text"][:300],
                    "reply": text})
        print(f"Replied to a comment: {cm['text'][:60]!r} -> {text[:80]!r}" if text else
              f"Skipped a comment: {cm['text'][:60]!r}")
    s["replied_comments"], s["comment_log"] = done[-1000:], log[-200:]
    if not replies_paused(s):
        s.pop("replies_error", None)        # it worked: the permission is there now
    save_state(s)


def recent_comments(s, n=8):
    """What viewers have been saying lately, for the prompt."""
    hooks = {p.get("media_id"): hook_of(p) for p in s["posts"]}
    rows = [x for x in s.get("comment_log", []) if x.get("comment")][-n:]
    if not rows:
        return ""
    return ("WHAT VIEWERS SAID LATELY (their questions are ideas for posts):\n" +
            "\n".join(f"- on {hooks.get(x['media_id'], '?')!r}: {x['comment'][:160]!r}"
                       + (f" (you replied: {x['reply'][:100]!r})" if x.get("reply") else " (skipped)")
                       for x in rows) + "\n\n")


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
        scene = {"text": str(sc.get("text", "")), "voice": str(sc.get("voice", "")),
                 "action": action, "label": str(sc.get("label", ""))[:28]}
        if sc.get("demo") in reel.DEMOS:
            scene["demo"] = sc["demo"]
        options = [str(o).strip()[:34] for o in (sc.get("options") or []) if str(o).strip()][:3]
        if action == "quiz" and options:
            answer = sc.get("answer")
            scene["options"] = options
            scene["answer"] = answer if isinstance(answer, int) and 0 <= answer < len(options) else -1
        out.append(scene)
    out = [sc for sc in out if sc["voice"].strip()]
    if out:
        out[-1].pop("demo", None)       # the rule card has no demo
    return out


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


def make_reel(scenes, stem, follow_line="", share_line=""):
    """The 3D + animated reel; if that fails for any reason, the plain text reel so the post still goes out."""
    if reel.clips_ready():
        try:
            return reel.render(scenes, stem, IMG_DIR, CONFIG, follow_line, share_line).relative_to(ROOT).as_posix()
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


def current_slot(s=None):
    """The latest posting time that has passed today, e.g. '2026-12-11#1'. None before the first one.
    Slot numbers are positions in the day's list of times, so new times go at the end of a list."""
    now = local_now()
    passed = [(datetime.time.fromisoformat(t), i) for i, t in enumerate(post_times(s))
              if now.time() >= datetime.time.fromisoformat(t)]
    return f"{now.date().isoformat()}#{max(passed)[1]}" if passed else None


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


def quiet_now():
    """Late at night nothing goes out, retries included: it waits for the morning."""
    q = CONFIG.get("quiet_hours_local")
    if not q:
        return False
    now, start, end = local_now().time(), datetime.time.fromisoformat(q[0]), datetime.time.fromisoformat(q[1])
    return now >= start or now < end if start > end else start <= now < end


def trials_paused(s):
    return time.time() < s.get("trials_paused_until", 0)


def trial_slot(s):
    """'2026-12-27#trial0' when a trial Reel is due: up to N a day inside the trial window, a few hours apart.
    Trial Reels go only to non-followers, so they're extra shots at reach that don't crowd the grid."""
    c = CONFIG.get("trials", {})
    if not c.get("enabled") or trials_paused(s):
        return None
    followers = s.get("followers", {})
    if followers and followers[max(followers)] < c.get("min_followers", 0):
        return None             # Instagram only offers trial Reels from about 200 followers
    now = local_now()
    if not datetime.time.fromisoformat(c.get("start_local", "09:00")) <= now.time() < \
            datetime.time.fromisoformat(c.get("until_local", "22:30")):
        return None
    day = now.date().isoformat()
    done = [p for p in s["posts"] if str(p.get("slot", "")).startswith(f"{day}#trial")]
    tried = done + [x for x in s.get("skipped_slots", []) if x.startswith(f"{day}#trial")]
    if len(tried) >= c.get("per_day", 2):
        return None
    last = max((posted_time(p) for p in s["posts"] if "#trial" in str(p.get("slot", ""))), default=0)
    if time.time() - last < c.get("min_gap_hours", 2) * 3600:
        return None
    for n in range(c.get("per_day", 2)):
        slot = f"{day}#trial{n}"
        if slot_free(s, slot):
            return slot
    return None


def next_slot(s):
    """(slot, kind) of the post that's due now, or (None, None): the Reel times first, then the carousel,
    then a trial Reel."""
    if quiet_now():
        return None, None
    slot = current_slot(s)
    if slot and slot_free(s, slot):
        return slot, ("reel" if reel_due(s) else "carousel")
    slot = carousel_slot(s)
    if slot:
        return slot, "carousel"
    slot = trial_slot(s)
    if slot:
        return slot, "trial"
    return None, None


def due():
    """Exit 10 if this run should post (a posting time passed with no post yet, or a retry is due)."""
    s = load_state()
    if quiet_now():
        print("Quiet hours: nothing goes out until morning.")
        return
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
    queue_used = bool(queue)
    if queue:
        update_scores(s)
        post = queue.pop(0)
        if queue:
            QUEUE_PATH.write_text(json.dumps(queue, indent=2) + "\n", encoding="utf-8")
        else:
            QUEUE_PATH.unlink()
        print(f"Using a queued post: {post.get('theme')}")
        data, kind = {"lessons": s["lessons"], "post": post}, ("carousel" if post.get("slides") else "reel")
        slot = current_slot(s)
        if not slot or not slot_free(s, slot):   # a queued post outside the schedule
            slot = f"{local_now().date().isoformat()}#extra{len(s['posts'])}"
    elif not alive(s):
        save_state(s)
        return
    else:
        update_scores(s)
        answer_comments(s)
        slot, kind = next_slot(s)
        if not slot:
            print("Nothing due right now.")
            save_state(s)
            return
        data = think(s, "reel" if kind == "trial" else kind, trial=kind == "trial")

    def skip(why):
        # Don't come back every hour for the same slot (each try can cost money); wait for the next one.
        print(why)
        s["skipped_slots"] = (s.get("skipped_slots", []) + [slot])[-30:]
        save_state(s)

    if data is None:
        return skip(f"No post for slot {slot}.")
    s["lessons"] = data.get("lessons", s["lessons"])[:12]
    post = data["post"]
    tags = [t for t in post.get("hashtags", []) if str(t).startswith("#")][:5]     # Instagram allows 5
    caption = post.get("caption", "") + ("\n\n" + " ".join(tags) if tags else "")
    stem = f"{today()}_{len(s['posts'])}"
    pending = {"date": today(), "slot": slot, "theme": post.get("theme"), "caption": caption[:2200],
               "hypothesis": post.get("hypothesis")}
    method = current_experiment() if not queue_used else None
    if method:
        pending["experiment"] = method["id"]
    if kind in ("reel", "trial"):
        scenes = clean_scenes(post.get("scenes") or [])
        if len(scenes) < 2:
            return skip("The answer had no usable scenes; skipping this slot.")
        follow = str(post.get("follow_line") or "").strip()[:48]
        share = str(post.get("share_line") or "").strip()[:60]
        pending.update(format="reel", trial=kind == "trial", concept=post.get("concept") or None,
                       series=str(post.get("series") or "").strip() or None, follow_line=follow or None,
                       share_line=share or None, scenes=scenes, video=make_reel(scenes, stem, follow, share))
        what = (("trial " if kind == "trial" else "") + f"reel, {len(scenes)} scenes: "
                + ", ".join(sc["action"] for sc in scenes))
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


def publish_container(container, base=GRAPH):
    """media_publish, retried: Instagram sometimes says 'Media ID is not available' for a container that's
    ready. Before each retry, check the container wasn't published after all, so nothing goes out twice."""
    for attempt in range(4):
        try:
            return graph_post(f"{IG_USER_ID}/media_publish", base=base, creation_id=container)["id"]
        except RuntimeError as e:
            print(f"Publish attempt {attempt + 1} failed: {e}")
            time.sleep(25)
            status = graph_get(container, fields="status_code").get("status_code")
            if status == "PUBLISHED":
                return recover_media_id()
            if attempt == 3 or status in ("ERROR", "EXPIRED"):
                raise


def recover_media_id():
    """The container went out even though Instagram reported an error: find the post it made (the newest one,
    if it's under 3 hours old). None if it can't be found; the post is still recorded, just not scored."""
    for item in graph_get(f"{IG_USER_ID}/media", fields="id,timestamp", limit=1).get("data", []):
        made = datetime.datetime.strptime(item["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        if time.time() - made < 3 * 3600:
            return item["id"]
    print("Published, but couldn't find the new post's id.")
    return None


def remember_container(container, api, trial=None):
    """Save the container on the pending post, so a retry reuses it instead of posting a second copy."""
    s = load_state()
    if s.get("pending"):
        s["pending"].update(container=container, container_api="new" if api == GRAPH_NEW else "old", trial=trial)
        save_state(s)


def earlier_container(p):
    """(container, api, status) of a container an earlier try of this post made, or None."""
    c = p.get("container")
    if not c:
        return None
    try:
        status = graph_get(c, fields="status_code").get("status_code")
    except Exception as e:
        print(f"Couldn't check the earlier container {c}: {e}")
        return None
    if status in ("ERROR", "EXPIRED", None):
        return None
    return c, (GRAPH_NEW if p.get("container_api") == "new" else GRAPH), status


def reel_container(p, url):
    """A Reel container; a trial Reel (non-followers only) when the post is a trial. If Instagram won't make a
    trial (the account isn't eligible yet, say), post it as a normal Reel and pause trials for 3 days."""
    common = dict(media_type="REELS", video_url=url, caption=p["caption"], is_ai_generated="true")
    if p.get("trial"):
        strategy = CONFIG.get("trials", {}).get("graduation", "SS_PERFORMANCE")
        trial = json.dumps({"graduation_strategy": strategy})
        try:
            try:
                cid = graph_post(f"{IG_USER_ID}/media", base=GRAPH_NEW, trial_params=trial, **common)["id"]
            except RuntimeError as e:
                if "is_ai_generated" not in str(e):
                    raise
                # the newer API version may not know this flag; don't let it block the trial
                lean = {k: v for k, v in common.items() if k != "is_ai_generated"}
                cid = graph_post(f"{IG_USER_ID}/media", base=GRAPH_NEW, trial_params=trial, **lean)["id"]
            return cid, GRAPH_NEW
        except RuntimeError as e:
            print(f"Instagram wouldn't make a trial Reel ({e}); posting it as a normal Reel.")
            s = load_state()
            s["trials_paused_until"] = time.time() + 3 * 86400
            s["trials_error"] = str(e)[:300]
            save_state(s)
            p["trial"] = False
            p["trial_error"] = str(e)[:300]
    return graph_post(f"{IG_USER_ID}/media", **common)["id"], GRAPH


def publish():
    s = load_state()
    p = s.get("pending")
    if not p:
        print("Nothing to publish.")
        return
    base = CONFIG["image_base_url"].rstrip("/")
    earlier = earlier_container(p)
    if earlier and earlier[2] == "PUBLISHED":
        print("An earlier try already went out; recording it instead of posting again.")
        media_id = recover_media_id()
    else:
        if earlier:
            container, api = earlier[0], earlier[1]
            print(f"Reusing container {container} from an earlier try.")
        elif p.get("video"):
            # Reel: synthetic voiceover, so it's labeled as AI-generated
            container, api = reel_container(p, f"{base}/{p['video']}")
            remember_container(container, api, p.get("trial"))
        else:
            container, api = feed_container(p, base), GRAPH
            remember_container(container, api)
        wait_until_ready(container, tries=12, every=30 if p.get("video") else 10)
        time.sleep(10)
        media_id = publish_container(container, api)
    p["media_id"] = media_id
    p["posted_ts"] = round(time.time())
    for k in ("container", "container_api", "attempts", "failed_at", "error"):
        p.pop(k, None)
    s = load_state()   # reel_container may have saved a trial pause
    s["posts"].append(p)
    s["pending"] = None
    save_state(s)
    kind = "trial reel" if p.get("trial") else ("reel" if p.get("video") else p.get("format", "post"))
    print(f"Posted {kind}! media id {media_id}")


def feed_container(p, base):
    urls = [f"{base}/{img}" for img in p["images"]]
    if len(urls) == 1:
        return graph_post(f"{IG_USER_ID}/media", image_url=urls[0], caption=p["caption"])["id"]
    # Instagram caps API calls per hour, so check on each item slowly instead of every few seconds.
    kids = [graph_post(f"{IG_USER_ID}/media", image_url=u, is_carousel_item="true")["id"] for u in urls]
    for k in kids:
        wait_until_ready(k, tries=12, every=10)
    return graph_post(f"{IG_USER_ID}/media", media_type="CAROUSEL",
                      children=",".join(kids), caption=p["caption"])["id"]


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
    if s.get("replies_error"):
        print(f"Comment replies paused: {s['replies_error'][:160]}")
    elif s.get("comment_log"):
        print(f"Comment replies so far: {sum(1 for x in s['comment_log'] if x.get('reply'))}")
    report = experiment_report(s)
    if report:
        print(report)
        w = experiment_winner(s)
        if test_over() and w:
            print(f"Winner so far: {w['name']}")
    print("Lessons:\n" + "\n".join(f"  - {l}" for l in s["lessons"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"due": due, "plan": plan, "publish": publish_safely, "status": status}.get(cmd, status)()
