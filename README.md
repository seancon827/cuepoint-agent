# Autonomous Instagram agent: setup

Runs free on GitHub Actions (checks twice an hour; four Reels a day at the times in `config.json`, plus two
trial Reels a day once the account has 200 followers; carousels are off because they reached 1-2 people). It thinks, makes a post, publishes it, then scores its old posts by engagement
and the followers they won, and learns from them.

## How it learns what wins followers
- **Goal:** `goal` in `config.json` (50 followers by 2026-12-29) is in every prompt, with the gap left.
- **Follows per post:** Instagram doesn't report follows for Reels, so each check shares the new followers
  between the posts that gained reach since the last check, in proportion to that reach (`follows_est` in
  `state.json`, plus a follow rate per 1,000 reach). `reward_weights` counts a follow as much as 500 reach.
- **Watch time:** Reels also record views, average watch time and skip rate (newer API version,
  `graph_api_version_new`), so the agent can tell a weak hook from a weak topic. Posts under 3 days old are
  re-checked every 3 hours.
- **Creativity:** each Reel picks a named concept (fix list, rescue trick, beginner vs pro, guess what's wrong,
  series episode...), so concepts can be compared. Every Reel ends on a "FOLLOW @cuepoint.daily" card with a
  reason to follow; series posts promise a next part, and open series are handed back until they're finished.

## Built for reach
- **Sends:** a DM send is one of Instagram's three top signals, weighted a little more for strangers. Every
  Reel ends with a yellow "Send this to the DJ who..." chip (`share_line`), and the agent sees which share lines
  got sent.
- **Hear the difference:** `demos.py` builds two original tracks and mixes them the wrong way and the right way
  (basslines clashing, kicks drifting, a slammed fader, a dead stop, clipping, a key clash, harsh highs, a track
  running out). A scene's `demo` plays one after its line with the beat cut, under a red WRONG or yellow RIGHT
  badge and a level meter; the hook gets a SOUND ON tag. Run `python demos.py` (needs numpy) to rebuild
  `assets/audio/demos/`.
- **Timely:** `moments` in `config.json` lists dated angles (post-Christmas first controllers, NYE gigs, new-year
  goals) that go into the prompt while they're live.
- **Search and hashtags:** captions open with the words people search for; at most 5 hashtags (Instagram's cap).
  No "comment a word" bait, which Instagram limits.

## Comment replies
- On each planning run (at most every 30 minutes) the agent reads new comments on posts from the last 14 days
  and answers each with a short, specific reply in the account's voice (one small low-effort model call), up to
  `replies.max_per_run`. It skips spam, bots, self-promotion and hostile comments, never asks for follows,
  DMs or comments, and never posts links. Replies only go to top-level comments (Instagram's rule).
- Answered and skipped comment ids are kept in `state.json` (`replied_comments`, `comment_log`), and the latest
  comments go into the prompt so viewers' questions become post ideas.
- Without `instagram_manage_comments` on the token, Instagram refuses; the agent pauses replies for 12 hours,
  shows the error in `status` and tries again, so it starts by itself once the permission is added.

## The 30-day growth test (Dec 30 - Jan 28)
- `experiments` in `config.json` runs one growth method per 3-day block: ride the moment (NYE, new controllers),
  hear the difference, a numbered series, six posts a day, short loops, deep dives, relatable moments, myths and
  hot takes, ask the audience, search how-tos.
- Every Reel in a block applies that block's method and keeps everything else on what's proven, so the method
  is the one thing that changes. Each post records its `experiment`.
- The prompt and `python agent.py status` show every block against the baseline (Dec 25-29): Reels, reach,
  follows per day, follows / saves / sends per 1k reach, skip rate and score per post.
- After the last block the winner (most follows per day, then score per post) becomes the default for about 70%
  of Reels, with the runner-up for the rest. A block's own schedule and budget (six times a day, $3) carry over
  if it wins. The ranking is recomputed every run, since posts keep gaining for a few days.

## Trial Reels
- Instagram only offers trial Reels from about 200 followers, so they wait for `trials.min_followers`.
- Two a day (`trials` in `config.json`), only shown to non-followers and kept off the grid unless they do well,
  when Instagram graduates them to the profile (`SS_PERFORMANCE`). They're for bolder experiments.
- If Instagram won't make a trial for this account, that post goes out as a normal Reel and trials pause 3 days.
- GitHub runs schedules late and drops many (about 4 runs a day), so each run posts everything that's due, up to
  3 posts. Nothing goes out in `quiet_hours_local` (11pm-7am Denver), retries included.

## How the Reels are made
- **Brain:** Claude Fable 5.2 (`model` in `config.json`) writes each Reel as 4-7 scenes: on-screen text,
  voiceover, which visual to show (`action`) and a label for the control in the shot.
- **3D:** `blender/build_clips.py` builds an original Cue Point controller in Blender and renders one 6-second
  clip per technique (bass swap, crossfader, hot cues, echo out...). `blender/encode_clips.sh` turns them into
  `assets/clips/*.mp4`. This runs once on your own computer, not on GitHub:
  `blender -b -P blender/build_clips.py -- --out build/clips && sh blender/encode_clips.sh build/clips`
- **Animation + sound:** `reel.py` cuts the clips to the voiceover and draws the animated layer on top
  (pop-in headline, control label, captions, swipe transitions, 2D diagrams for phrasing, beatmatching,
  keys and levels), then mixes the Piper voice over an original 124 BPM loop (`assets/audio/bed_124.wav`).
  If anything in it fails, the agent falls back to the plain text reel so the post still goes out.

## How the carousels are made
- **When:** Reels go out at every time in `post_times_local`. On top of those, a carousel goes out at
  `carousels.time_local` (3pm Denver) every `carousels.every_days` days. If it's past `until_local`, it waits
  for its next day instead of posting late at night.
- **Brain:** Fable picks a concept (copy-these-settings, spot-the-mistake, one transition slide by slide,
  myth vs truth...) and writes 5-8 slides: a cover, numbered steps, an "instead of / do this" compare, and the rule.
- **3D:** the same Blender scene renders two 4:5 stills per technique, plus where each control sits in the frame
  (`assets/stills/points.json`), so `carousel.py` can circle the exact knob a slide talks about:
  `blender -b -P blender/build_clips.py -- --stills --out build/stills --width 1080 --height 1350 --samples 64 --lens-mul 1.1`
  then `sh blender/encode_stills.sh build/stills`.
- If the 3D slides fail for any reason, the agent posts plain text slides instead.

## 1. Instagram (Instagram API with Facebook Login, through the Cue Point DJ Tips Page)
1. Instagram account @cuepoint.daily is a professional account linked to the Facebook Page.
2. Meta developer app, token from Facebook Login (`graph.facebook.com`) with `instagram_basic`,
   `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement`, and
   `instagram_manage_comments` for the comment replies.
3. The token lasts about 60 days. Put a reminder in your phone to generate a new one and update the secret.
4. IG user ID = the account ID shown next to @cuepoint.daily on that same setup page.

## 2. GitHub (10 min)
8. Make a new PUBLIC repo (public so Instagram can download the images).
   Upload all these files, keeping the `.github/workflows/daily.yml` path.
9. Repo → Settings → Secrets and variables → Actions → add:
   `ANTHROPIC_API_KEY`, `IG_USER_ID`, `IG_ACCESS_TOKEN`
10. Edit `config.json`:
    - Fill in the `account` section (what the page is about).
    - Set `image_base_url` to your GitHub username and repo name.
    - Set your budgets.

## 3. Turn it on
11. Repo → Actions tab → enable workflows → "instagram-agent" → "Run workflow" to test.
12. From then on it runs every day by itself.

## Checking on it
- `state.json` in the repo = its brain: spending, every post, scores, followers, lessons.
- Its "lessons" list is the clearest view of what it has figured out.
- To pause it: Actions tab → instagram-agent → "..." → Disable workflow.
- Also set a spend limit in the Claude Console as a backup.
