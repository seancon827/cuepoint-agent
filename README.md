# Autonomous Instagram agent: setup

Runs free on GitHub Actions once a day. It thinks, makes a post, publishes it,
then scores its old posts by engagement and learns from them.

## 1. Instagram (uses Instagram Login, no Facebook Page)
1. Instagram account @cuepoint.daily is a Creator account.
2. Meta developer app with the Instagram use case ("Instagram API with Instagram Login"),
   permissions `instagram_business_basic`, `instagram_business_content_publish`, `instagram_business_manage_insights`.
3. In the app's Instagram API setup, @cuepoint.daily is added and a token is generated.
   That token lasts about 60 days. Put a reminder in your phone to generate a new one and update the secret.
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
