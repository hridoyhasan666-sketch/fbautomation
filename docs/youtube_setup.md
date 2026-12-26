# YouTube Shorts setup (one time, about 15 minutes)

After this, every reel you approve in Telegram is also uploaded to your YouTube channel as a Short,
set to go public at the same minute as on Facebook. You still approve only once.

## 1. Google Cloud project
1. Go to https://console.cloud.google.com/ and create a project (any name, e.g. "Sincerely Yours").
2. **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.

## 2. OAuth consent screen
1. **APIs & Services → OAuth consent screen** (or "Google Auth Platform").
2. User type **External**. Fill in app name and your email; skip the optional fields.
3. Under **Audience**, press **Publish app** so it says **In production**.
   Leave it unverified. Google shows an "unverified app" warning when you sign in; click
   **Advanced → Go to (app name)**. Don't leave it in **Testing**, because then the login expires every 7 days.

## 3. OAuth client
1. **APIs & Services → Credentials → Create credentials → OAuth client ID**.
2. Application type **Desktop app**. Create it, then copy the **Client ID** and **Client secret**.

## 4. Get the refresh token (on your PC)
```
python -m ops.youtube_auth
```
Paste the client ID and secret when asked, sign in with the Google account that owns the channel,
and choose the channel if Google asks. The script prints the channel name and the refresh token.

## 5. GitHub secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**, add:
- `YOUTUBE_CLIENT_ID`
- `YOUTUBE_CLIENT_SECRET`
- `YOUTUBE_REFRESH_TOKEN`

That's all. The next "Process Approvals" run (every 10 minutes) uploads any reel that is
scheduled on Facebook and not yet on YouTube, and Telegram sends you the Shorts link.

## 6. Important: YouTube's API audit
YouTube makes every video uploaded through an **unaudited** API project **private**, and it can't be
made public until the project passes YouTube's (free) compliance audit. Until then, the Shorts upload
fine but stay private.
Apply here: https://support.google.com/youtube/contact/yt_api_form (choose the audit / quota form,
and say it is a personal tool uploading your own channel's videos). It usually takes a few days to a few weeks.
If the first Shorts show "Locked (private)" in YouTube Studio, that is this audit, not a bug.

## Retitle reels already on YouTube
```
python -m ops.youtube_seo_update            # shows the new titles, changes nothing
python -m ops.youtube_seo_update --apply    # puts them on YouTube
```
This needs a login that may edit videos. If yours was made before 2026-12-26, do step 4 again and replace the
token in `.env` and in the GitHub secret. The old titles are kept in `data/youtube_seo_plan.json`.

## Settings
In `config.yaml` under `youtube:` you can turn it off with `enabled: false`, and change the daily cap
(`uploads_per_day`, default 6, which fits the default API quota).
