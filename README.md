# Autonomous Instagram agent: setup

Runs free on GitHub Actions once a day. It thinks, makes a post, publishes it,
then scores its old posts by engagement and learns from them.

## 1. Instagram (about 20 min, one time)
1. Make the new Instagram account.
2. Switch it to a Professional account (Settings → Account type → Creator).
3. Make a Facebook Page and link the Instagram account to it.
4. Go to developers.facebook.com → create an app (type: Business).
   Add the "Instagram Graph API" product.
5. In Graph API Explorer, generate a token with these permissions:
   `instagram_basic, instagram_content_publish, instagram_manage_insights, pages_show_list, pages_read_engagement`
6. Convert it to a long-lived token (Access Token Debugger → "Extend").
   It lasts about 60 days. Put a reminder in your phone to renew it.
7. Find your IG user ID: in Graph API Explorer run
   `me/accounts?fields=instagram_business_account` and copy the `instagram_business_account` id.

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
